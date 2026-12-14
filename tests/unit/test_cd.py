"""CD : le rôle assumé par GitHub Actions, et le contrat entre le workflow et les stacks.

Ces tests protègent surtout la sécurité du rôle : une condition OIDC trop large permettrait à n'importe quel
dépôt GitHub, ou à n'importe quelle branche, de déployer dans le compte.
"""

import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from advanced_chatbot.cd_stack import CDK_BOOTSTRAP_QUALIFIER, DEPLOY_ROLE_BASE_NAME, GITHUB_OIDC_HOST
from tests.helpers import ACCOUNT, REGION, ROOT, build_app, make_config, template

REPO = "Samuel-engineer/advanced_chatbot"
FRONTEND = {
    "frontend_repo_owner": "Samuel-engineer",
    "frontend_repo_name": "advanced_chatbot",
    "frontend_branch": "master",
}
CD_WORKFLOW = (ROOT / ".github" / "workflows" / "cd.yml").read_text(encoding="utf-8")
DEPLOY_WORKFLOW = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
# cd.yml enchaîne les environnements, deploy.yml déploie l'un d'eux
WORKFLOW = CD_WORKFLOW + "\n" + DEPLOY_WORKFLOW


def cd_template(env_name="dev", **overrides):
    values = {"cd_repository": REPO, **overrides}
    if env_name == "prod":
        values.setdefault("removal_policy_destroy", False)
    _, stacks = build_app(make_config(env_name, **values), include_cd=True)
    return template(stacks[f"{env_name}-cd"])


def deploy_role(tpl):
    roles = tpl.find_resources("AWS::IAM::Role")
    assert len(roles) == 1
    return next(iter(roles.values()))["Properties"]


def statements(tpl):
    found = []
    for policy in tpl.find_resources("AWS::IAM::Policy").values():
        for st in policy["Properties"]["PolicyDocument"]["Statement"]:
            actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
            res = st["Resource"] if isinstance(st["Resource"], list) else [st["Resource"]]
            found.append({"effect": st["Effect"], "actions": sorted(actions), "resources": res})
    return found


# --------------------------------------------------------------------------------------------
# La stack CD n'est jamais déployée par le pipeline lui-même
# --------------------------------------------------------------------------------------------
def test_la_stack_cd_n_est_pas_dans_les_stacks_par_defaut():
    _, stacks = build_app(make_config("dev", cd_repository=REPO))
    assert "dev-cd" not in stacks


def test_la_stack_cd_exige_un_depot():
    with pytest.raises(ValueError, match="cd_repository"):
        build_app(make_config("dev"), include_cd=True)


@pytest.mark.parametrize(
    "bad", ["Samuel-engineer", "a/b/c", "https://github.com/a/b", "a b/c", "a@x/b", "a@/b@1", "a@1/b@"]
)
def test_un_depot_mal_forme_est_rejete(bad):
    with pytest.raises(ValidationError, match="cd_repository"):
        make_config("dev", cd_repository=bad)


# --------------------------------------------------------------------------------------------
# Confiance : seul ce dépôt, dans l'environnement GitHub du même nom, peut assumer le rôle
# --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("env_name", ["dev", "prod"])
def test_seul_ce_depot_dans_cet_environnement_peut_assumer_le_role(env_name):
    trust = deploy_role(cd_template(env_name))["AssumeRolePolicyDocument"]["Statement"]

    assert len(trust) == 1
    statement = trust[0]
    assert statement["Action"] == "sts:AssumeRoleWithWebIdentity"
    # StringEquals (et non StringLike) : aucun joker possible sur le dépôt ou l'environnement
    assert statement["Condition"] == {
        "StringEquals": {
            f"{GITHUB_OIDC_HOST}:aud": "sts.amazonaws.com",
            f"{GITHUB_OIDC_HOST}:sub": f"repo:{REPO}:environment:{env_name}",
        }
    }


def test_le_format_immuable_du_sub_github_est_accepte_tel_quel():
    """Dépôts récents : GitHub ajoute les identifiants numériques du propriétaire et du dépôt dans le sub."""
    immutable = "Samuel-engineer@190838025/advanced_chatbot@1492737556"
    trust = deploy_role(cd_template(cd_repository=immutable))["AssumeRolePolicyDocument"]["Statement"][0]

    assert trust["Condition"]["StringEquals"][f"{GITHUB_OIDC_HOST}:sub"] == f"repo:{immutable}:environment:dev"


def test_session_limitee_a_une_heure():
    assert deploy_role(cd_template())["MaxSessionDuration"] == 3600


def test_le_fournisseur_oidc_n_est_cree_que_si_demande():
    """Un compte AWS refuse un second fournisseur pour la même URL : un seul environnement par compte le crée."""
    created = cd_template(cd_create_oidc_provider=True).find_resources("AWS::IAM::OIDCProvider")
    imported = cd_template(cd_create_oidc_provider=False).find_resources("AWS::IAM::OIDCProvider")

    assert len(created) == 1
    assert next(iter(created.values()))["Properties"]["Url"] == f"https://{GITHUB_OIDC_HOST}"
    assert imported == {}


# --------------------------------------------------------------------------------------------
# Permissions : passer par les rôles du bootstrap CDK et lancer le build, rien d'autre
# --------------------------------------------------------------------------------------------
def test_le_role_n_a_que_les_trois_permissions_prevues():
    found = statements(cd_template())

    assert found == [
        {
            "effect": "Allow",
            "actions": ["sts:AssumeRole"],
            "resources": [f"arn:aws:iam::{ACCOUNT}:role/cdk-{CDK_BOOTSTRAP_QUALIFIER}-*-{ACCOUNT}-{REGION}"],
        },
        {
            "effect": "Allow",
            "actions": ["amplify:GetJob", "amplify:StartJob"],
            "resources": [f"arn:aws:amplify:{REGION}:{ACCOUNT}:apps/*/branches/*/jobs/*"],
        },
        {
            "effect": "Allow",
            "actions": ["cloudformation:DescribeStacks"],
            "resources": [f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/dev-FrontendStack/*"],
        },
    ]


def test_aucune_policy_geree_ni_inline_sur_le_role():
    role = deploy_role(cd_template())
    assert "ManagedPolicyArns" not in role
    assert "Policies" not in role


@pytest.mark.parametrize("env_name", ["dev", "prod"])
def test_l_arn_construit_par_le_workflow_designe_le_role_de_la_stack(env_name):
    """Le workflow ne lit plus l'ARN dans une variable : il le reconstruit. Les deux doivent rester identiques."""
    role_name = deploy_role(cd_template(env_name))["RoleName"]
    assert role_name == f"{env_name}-{DEPLOY_ROLE_BASE_NAME}"

    # Ce que le workflow produit pour cet environnement (même substitution que GitHub Actions)
    line = next(line.strip() for line in WORKFLOW.splitlines() if line.strip().startswith("role-to-assume:"))
    built = (
        line.removeprefix("role-to-assume:")
        .strip()
        .replace("${{ vars.AWS_ACCOUNT_ID }}", ACCOUNT)
        .replace("${{ inputs.environment }}", env_name)
    )
    assert built == f"arn:aws:iam::{ACCOUNT}:role/{role_name}"


# --------------------------------------------------------------------------------------------
# Contrat entre le workflow et les stacks : un nom qui diverge casse le CD sans erreur de test ailleurs
# --------------------------------------------------------------------------------------------
def test_le_workflow_lit_des_sorties_qui_existent_dans_la_stack_frontend():
    _, stacks = build_app(make_config("dev", **FRONTEND))
    outputs = set(template(stacks["dev-frontend"]).to_json()["Outputs"])

    used = set(re.findall(r"\.\[\$s\]\.(\w+)", WORKFLOW))
    assert used == {"AmplifyAppId", "AmplifyBranchName", "FrontendUrl"}
    assert used <= outputs
    assert "${{ inputs.environment }}-FrontendStack" in WORKFLOW


def test_le_build_amplify_n_est_lance_que_par_le_cd():
    """Avec auto_build, un push lancerait un second build en parallèle, avant la mise à jour de CHAT_API_URL."""
    _, stacks = build_app(make_config("dev", **FRONTEND))
    branch = next(iter(template(stacks["dev-frontend"]).find_resources("AWS::Amplify::Branch").values()))

    assert branch["Properties"]["EnableAutoBuild"] is False
    assert "aws amplify start-job" in WORKFLOW


def test_le_workflow_utilise_oidc_et_l_environnement_attendu_par_le_role():
    assert "id-token: write" in WORKFLOW
    assert "AWS_DEPLOY_ROLE_ARN" not in WORKFLOW  # ARN construit, plus de variable à recopier
    # Le nom d'environnement GitHub doit correspondre exactement à env_name (condition `sub` du rôle)
    assert "environment: ${{ inputs.environment }}" in DEPLOY_WORKFLOW
    assert "options: [dev, prod]" in CD_WORKFLOW
    # Aucun identifiant AWS statique
    assert "aws-access-key-id" not in WORKFLOW
    assert "AWS_SECRET_ACCESS_KEY" not in WORKFLOW


def test_le_pipeline_ne_deploie_jamais_la_stack_cd():
    code = [line for line in WORKFLOW.splitlines() if not line.strip().startswith("#")]
    deploy_command = next(line for line in code if "aws-cdk@2 deploy" in line)
    assert "--all" in deploy_command
    assert not any("cd=true" in line for line in code)


def test_le_deploiement_automatique_exige_une_ci_reussie_sur_un_push():
    assert "github.event.workflow_run.conclusion == 'success'" in WORKFLOW
    assert "github.event.workflow_run.event == 'push'" in WORKFLOW
    assert "ref: ${{ env.DEPLOY_SHA }}" in WORKFLOW  # le commit validé, pas la tête de branche


def test_cdk_json_reste_valide_pour_le_cd():
    environments = json.loads(Path(ROOT / "cdk.json").read_text(encoding="utf-8"))["context"]["environments"]
    creators = [name for name, values in environments.items() if values.get("cd_create_oidc_provider")]
    assert len(creators) <= 1, f"Plusieurs environnements créent le fournisseur OIDC : {creators}"


# --------------------------------------------------------------------------------------------
# Trunk-based CD : master -> dev -> approbation -> prod, avec le même commit
# --------------------------------------------------------------------------------------------
def test_prod_attend_dev_et_reutilise_le_meme_commit():
    dev_job, prod_job = CD_WORKFLOW.split("\n  prod:\n")
    assert "environment: dev" in dev_job
    assert "needs: dev" in prod_job
    assert "needs.dev.result == 'success'" in prod_job
    assert "environment: prod" in prod_job
    sha = "sha: ${{ github.event.workflow_run.head_sha || inputs.sha || github.sha }}"
    assert sha in dev_job
    assert sha in prod_job


def test_l_approbation_de_prod_repose_sur_l_environnement_github():
    """Le job qui déploie déclare `environment: <env>` : c'est là que GitHub applique les relecteurs obligatoires."""
    assert "environment: ${{ inputs.environment }}" in DEPLOY_WORKFLOW


def test_seuls_dev_et_prod_existent():
    environments = json.loads(Path(ROOT / "cdk.json").read_text(encoding="utf-8"))["context"]["environments"]
    assert sorted(environments) == ["dev", "prod"]
    assert environments["prod"].get("frontend_repo_owner"), "prod doit déployer le frontend"
    assert environments["prod"].get("cd_repository"), "prod doit avoir sa stack CD"


def test_un_commit_deploye_est_complet_et_appartient_a_master():
    assert "^[0-9a-f]{40}$" in DEPLOY_WORKFLOW
    assert "git merge-base --is-ancestor" in DEPLOY_WORKFLOW
    # Le commit saisi à la main ne doit jamais être inséré dans un script : il passe par une variable d'environnement
    others = [line for line in DEPLOY_WORKFLOW.splitlines() if "DEPLOY_SHA:" not in line]
    assert "${{ inputs.sha }}" not in "\n".join(others)


def test_l_url_du_frontend_est_fournie_a_cognito_par_le_cd():
    assert "APP_AUTH_SITE_URLS" in DEPLOY_WORKFLOW
    assert "cloudformation describe-stacks" in DEPLOY_WORKFLOW
    assert "--exclusively" in DEPLOY_WORKFLOW
    assert '"$TARGET_ENV-AuthStack"' in DEPLOY_WORKFLOW
    _, stacks = build_app(make_config("dev", **FRONTEND))
    assert stacks["dev-auth"].stack_name == "dev-AuthStack"
