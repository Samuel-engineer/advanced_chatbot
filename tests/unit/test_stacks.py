"""Assertions sur les templates CloudFormation : sécurité, isolation entre environnements, coûts."""

import pytest
from aws_cdk import assertions

from tests.helpers import build_app, make_config, template


@pytest.fixture(scope="module")
def envs():
    """dev et prod synthétisés dans la même app (comme deux déploiements dans le même compte)."""
    dev_cfg, prod_cfg = make_config("dev"), make_config("prod", reserved_concurrency=50, enable_access_logs=True)
    _, stacks = build_app(dev_cfg, prod_cfg)
    return {
        "dev": {"cfg": dev_cfg, "api": template(stacks["dev-api"]), "finops": template(stacks["dev-finops"])},
        "prod": {"cfg": prod_cfg, "api": template(stacks["prod-api"]), "finops": template(stacks["prod-finops"])},
    }


def resources(tpl, type_):
    return tpl.find_resources(type_)


def statements(tpl):
    """Toutes les déclarations IAM (Allow) des policies du template, avec actions et ressources en listes."""
    found = []
    for policy in resources(tpl, "AWS::IAM::Policy").values():
        for st in policy["Properties"]["PolicyDocument"]["Statement"]:
            actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
            res = st["Resource"] if isinstance(st["Resource"], list) else [st["Resource"]]
            found.append({"actions": actions, "resources": res, "effect": st["Effect"]})
    return found


# --------------------------------------------------------------------------------------------
# IAM : moindre privilège
# --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("env_name", ["dev", "prod"])
def test_aucun_droit_bedrock_dynamodb_ou_logs_n_est_ouvert_a_toutes_les_ressources(envs, env_name):
    for st in statements(envs[env_name]["api"]):
        sensitive = [a for a in st["actions"] if a.startswith(("bedrock:", "dynamodb:", "logs:"))]
        if sensitive:
            assert "*" not in st["resources"], f"Ressource '*' pour {sensitive}"
            assert not any(a.endswith(":*") for a in sensitive), f"Action générique : {sensitive}"


def test_la_lambda_n_a_que_query_et_putitem_sur_l_historique(envs):
    tpl = envs["dev"]["api"]
    dynamodb_statements = [st for st in statements(tpl) if any(a.startswith("dynamodb:") for a in st["actions"])]

    assert len(dynamodb_statements) == 1
    assert sorted(dynamodb_statements[0]["actions"]) == ["dynamodb:PutItem", "dynamodb:Query"]
    # Pas de Scan, de Delete ni d'UpdateItem : un client ne peut pas vider ou parcourir la table


def test_les_regles_de_confiance_de_bedrock_sont_limitees_au_compte(envs):
    """Le rôle de logging Bedrock et la clé KMS ne doivent pas être utilisables par un autre compte."""
    roles = resources(envs["dev"]["finops"], "AWS::IAM::Role")
    logging_roles = [
        r for r in roles.values() if "bedrock.amazonaws.com" in str(r["Properties"]["AssumeRolePolicyDocument"])
    ]
    assert logging_roles
    for role in logging_roles:
        trust = str(role["Properties"]["AssumeRolePolicyDocument"])
        assert "aws:SourceAccount" in trust
        assert "aws:SourceArn" in trust


# --------------------------------------------------------------------------------------------
# Historique : TTL, chiffrement, protection en production
# --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("env_name", ["dev", "prod"])
def test_table_historique_ttl_cle_et_facturation(envs, env_name):
    envs[env_name]["api"].has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "KeySchema": [
                {"AttributeName": "session_id", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            "TimeToLiveSpecification": {"AttributeName": "expires_at", "Enabled": True},
            "BillingMode": "PAY_PER_REQUEST",
            "SSESpecification": {"SSEEnabled": True},
        },
    )


def test_table_historique_protegee_en_prod_et_jetable_en_dev(envs):
    prod_table = next(iter(resources(envs["prod"]["api"], "AWS::DynamoDB::Table").values()))
    dev_table = next(iter(resources(envs["dev"]["api"], "AWS::DynamoDB::Table").values()))

    assert prod_table["DeletionPolicy"] == "Retain"
    assert prod_table["Properties"]["DeletionProtectionEnabled"] is True
    assert prod_table["Properties"]["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"] is True
    assert dev_table["DeletionPolicy"] == "Delete"
    assert dev_table["Properties"]["DeletionProtectionEnabled"] is False


def test_la_lambda_recoit_la_configuration_de_l_historique(envs):
    for env_name in ("dev", "prod"):
        cfg = envs[env_name]["cfg"]
        envs[env_name]["api"].has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": assertions.Match.object_like(
                        {
                            "HISTORY_TTL_SECONDS": str(cfg.session_ttl_hours * 3600),
                            "HISTORY_MAX_MESSAGES": str(cfg.history_max_messages),
                        }
                    )
                },
                "ReservedConcurrentExecutions": cfg.reserved_concurrency,
                "TracingConfig": {"Mode": "Active"},
            },
        )


# --------------------------------------------------------------------------------------------
# Conservation des données : rien ne disparaît en production
# --------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("env_name", "policy"),
    [("prod", "Retain"), ("dev", "Delete")],
)
def test_politique_de_suppression_des_donnees(envs, env_name, policy):
    stateful = ("AWS::Logs::LogGroup", "AWS::S3::Bucket", "AWS::KMS::Key", "AWS::DynamoDB::Table")
    for tpl in (envs[env_name]["api"], envs[env_name]["finops"]):
        for type_ in stateful:
            for name, res in resources(tpl, type_).items():
                assert res["DeletionPolicy"] == policy, f"{type_} {name} : {res['DeletionPolicy']} (attendu {policy})"


# --------------------------------------------------------------------------------------------
# Isolation : deux environnements dans le même compte ne doivent pas se marcher dessus
# --------------------------------------------------------------------------------------------
NAMED = {
    "AWS::DynamoDB::Table": "TableName",
    "AWS::Lambda::Function": "FunctionName",
    "AWS::Bedrock::Prompt": "Name",
    "AWS::Bedrock::Guardrail": "Name",
    "AWS::ApiGatewayV2::Api": "Name",
    "AWS::SNS::Topic": "TopicName",
    "AWS::CloudWatch::Alarm": "AlarmName",
    "AWS::Logs::LogGroup": "LogGroupName",
}


def physical_names(env):
    names = set()
    for tpl in (env["api"], env["finops"]):
        for type_, prop in NAMED.items():
            names.update(r["Properties"][prop] for r in resources(tpl, type_).values() if prop in r["Properties"])
        names.update(r["Properties"]["Budget"]["BudgetName"] for r in resources(tpl, "AWS::Budgets::Budget").values())
    return names


def test_aucun_nom_de_ressource_n_est_partage_entre_environnements(envs):
    dev_names, prod_names = physical_names(envs["dev"]), physical_names(envs["prod"])

    assert len(dev_names) >= 12  # garde-fou : la collecte a bien trouvé les ressources
    assert dev_names.isdisjoint(prod_names), f"Noms communs : {dev_names & prod_names}"


def test_l_identifiant_de_la_version_du_prompt_depend_du_contenu():
    """Une version de prompt est figée : son identifiant doit dépendre du contenu, sinon rien ne se met à jour."""
    _, stacks_a = build_app(make_config("dev", bedrock_model_id="amazon.nova-lite-v1:0"))
    _, stacks_b = build_app(make_config("dev", bedrock_model_id="amazon.nova-pro-v1:0"))

    ids_a = set(resources(template(stacks_a["dev-api"]), "AWS::Bedrock::PromptVersion"))
    ids_b = set(resources(template(stacks_b["dev-api"]), "AWS::Bedrock::PromptVersion"))

    assert ids_a != ids_b


# --------------------------------------------------------------------------------------------
# Coûts et alertes
# --------------------------------------------------------------------------------------------
def test_deux_budgets_avec_les_trois_alertes(envs):
    budgets = list(resources(envs["dev"]["finops"], "AWS::Budgets::Budget").values())
    assert len(budgets) == 2

    filters = []
    for budget in budgets:
        alerts = {
            (n["Notification"]["NotificationType"], n["Notification"]["Threshold"])
            for n in budget["Properties"]["NotificationsWithSubscribers"]
        }
        assert alerts == {("ACTUAL", 80), ("FORECASTED", 90), ("ACTUAL", 100)}
        filters.append(set(budget["Properties"]["Budget"]["CostFilters"]))
    assert {"Service"} in filters
    assert {"TagKeyValue"} in filters


def test_budgets_et_seuil_de_tokens_suivent_la_configuration(envs):
    cfg = envs["prod"]["cfg"]
    amounts = {
        r["Properties"]["Budget"]["BudgetLimit"]["Amount"]
        for r in resources(envs["prod"]["finops"], "AWS::Budgets::Budget").values()
    }
    assert amounts == {cfg.monthly_budget_usd, cfg.infra_budget_usd}
    envs["prod"]["api"].has_resource_properties(
        "AWS::CloudWatch::Alarm", {"MetricName": "TotalTokens", "Threshold": cfg.max_tokens_per_hour}
    )


def test_toutes_les_alarmes_notifient_le_topic_sns(envs):
    alarms = resources(envs["dev"]["api"], "AWS::CloudWatch::Alarm")

    assert len(alarms) == 6
    for name, alarm in alarms.items():
        assert alarm["Properties"].get("AlarmActions"), f"L'alarme {name} n'a aucune action"


# --------------------------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------------------------
def test_une_seule_route_post_chat(envs):
    routes = resources(envs["dev"]["api"], "AWS::ApiGatewayV2::Route")
    assert [r["Properties"]["RouteKey"] for r in routes.values()] == ["POST /chat"]


@pytest.mark.parametrize(("env_name", "expected"), [("dev", False), ("prod", True)])
def test_logs_d_acces_actives_selon_l_environnement(envs, env_name, expected):
    stage = next(iter(resources(envs[env_name]["api"], "AWS::ApiGatewayV2::Stage").values()))
    assert ("AccessLogSettings" in stage["Properties"]) is expected
    assert stage["Properties"]["DefaultRouteSettings"]["ThrottlingRateLimit"] > 0


def test_le_bucket_de_logs_bedrock_est_prive_chiffre_et_expire(envs):
    envs["prod"]["finops"].has_resource_properties(
        "AWS::S3::Bucket",
        {
            "PublicAccessBlockConfiguration": {
                "BlockPublicAcls": True,
                "BlockPublicPolicy": True,
                "IgnorePublicAcls": True,
                "RestrictPublicBuckets": True,
            },
            "BucketEncryption": assertions.Match.object_like({}),
            "LifecycleConfiguration": {"Rules": [assertions.Match.object_like({"Status": "Enabled"})]},
        },
    )
    envs["prod"]["finops"].has_resource_properties(
        "AWS::S3::BucketPolicy",
        {
            "PolicyDocument": {
                "Statement": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {"Effect": "Deny", "Condition": {"Bool": {"aws:SecureTransport": "false"}}}
                        )
                    ]
                )
            }
        },
    )
