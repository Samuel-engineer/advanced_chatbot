"""Stack frontend (Amplify Hosting) : ce qui, si c'était faux, donnerait un site qui se déploie mais ne marche pas."""

import json

import pytest
from pydantic import ValidationError

from tests.helpers import build_app, make_config, template

REPO = {"frontend_repo_owner": "Samuel-engineer", "frontend_repo_name": "advanced_chatbot", "frontend_branch": "master"}


def frontend_template(env_name="dev", **overrides):
    _, stacks = build_app(make_config(env_name, **{**REPO, **overrides}))
    return template(stacks[f"{env_name}-frontend"])


def single(tpl, type_):
    resources = tpl.find_resources(type_)
    assert len(resources) == 1
    return next(iter(resources.values()))["Properties"]


# --------------------------------------------------------------------------------------------
# Activation : la stack n'existe que si le dépôt est renseigné
# --------------------------------------------------------------------------------------------
def test_pas_de_stack_frontend_sans_depot():
    _, stacks = build_app(make_config("dev"))
    assert sorted(stacks) == ["dev-api", "dev-auth", "dev-finops"]


def test_stack_frontend_creee_quand_le_depot_est_renseigne():
    _, stacks = build_app(make_config("dev", **REPO))
    assert "dev-frontend" in stacks


@pytest.mark.parametrize("partial", [{"frontend_repo_owner": "x"}, {"frontend_repo_name": "y"}])
def test_un_depot_incomplet_est_rejete(partial):
    with pytest.raises(ValidationError, match="frontend_repo"):
        make_config("dev", **partial)


# --------------------------------------------------------------------------------------------
# Ce dont Next.js a besoin pour fonctionner sur Amplify
# --------------------------------------------------------------------------------------------
def test_application_next_js_avec_rendu_serveur_depuis_le_bon_depot():
    app = single(frontend_template(), "AWS::Amplify::App")

    # Avec WEB, Amplify sert .next comme des fichiers statiques depuis S3 : aucun index.html, donc 404 sur /
    assert app["Platform"] == "WEB_COMPUTE"  # la route /api/chat exige du rendu serveur
    assert app["Repository"] == "https://github.com/Samuel-engineer/advanced_chatbot"


def test_la_racine_du_monorepo_est_identique_dans_la_variable_et_dans_le_build_spec():
    app = single(frontend_template(), "AWS::Amplify::App")
    variables = {v["Name"]: v["Value"] for v in app["EnvironmentVariables"]}

    assert variables["AMPLIFY_MONOREPO_APP_ROOT"] == "frontend"
    assert "appRoot: frontend" in app["BuildSpec"]


def test_l_url_de_l_api_est_transmise_au_serveur_next_js():
    """Sans l'écriture dans .env.production, la variable n'existe pas au runtime et /api/chat retombe
    sur le Vercel AI Gateway sans que rien ne signale l'erreur."""
    app = single(frontend_template(), "AWS::Amplify::App")
    variables = {v["Name"]: v["Value"] for v in app["EnvironmentVariables"]}

    # Valeur issue de la stack API (export CloudFormation), terminée par /chat
    chat_url = json.dumps(variables["CHAT_API_URL"])
    assert "Fn::ImportValue" in chat_url
    assert "dev-ApiStack" in chat_url
    assert chat_url.rstrip('"]} ').endswith("/chat")
    # Passage de la variable de build au runtime
    assert "env | grep -E '^(CHAT_API_URL|AUTH_[A-Z_]+)=' >> .env.production" in app["BuildSpec"]


def test_la_configuration_d_authjs_est_transmise_au_serveur_next_js():
    app = single(frontend_template(), "AWS::Amplify::App")
    variables = {v["Name"]: v["Value"] for v in app["EnvironmentVariables"]}

    assert "AUTH_URL" not in variables  # défini sur la branche, voir le test suivant
    for name in ("AUTH_COGNITO_ID", "AUTH_COGNITO_ISSUER", "AUTH_COGNITO_DOMAIN"):
        assert "dev-AuthStack" in json.dumps(variables[name]), name  # export de la stack Auth
    # Le secret de session est une référence dynamique, jamais une valeur dans le template
    assert "{{resolve:secretsmanager:" in json.dumps(variables["AUTH_SECRET"])


def test_auth_url_est_l_adresse_publique_de_la_branche():
    """Sur Amplify, le serveur Next.js voit Host: localhost:3000. Sans AUTH_URL, la redirect_uri envoyée à
    Cognito serait https://localhost:3000/... et la connexion échouerait."""
    tpl = frontend_template()
    branch = single(tpl, "AWS::Amplify::Branch")
    variables = {v["Name"]: v["Value"] for v in branch["EnvironmentVariables"]}
    auth_url = json.dumps(variables["AUTH_URL"])
    assert "https://master." in auth_url
    assert "DefaultDomain" in auth_url
    # La commande du build copie aussi AUTH_URL dans .env.production
    assert "AUTH_[A-Z_]+" in single(tpl, "AWS::Amplify::App")["BuildSpec"]


def test_le_token_github_n_est_jamais_ecrit_dans_le_template():
    tpl = frontend_template()
    app = single(tpl, "AWS::Amplify::App")

    # Référence dynamique résolue par CloudFormation au déploiement (clé JSON "github-token" du secret)
    secret_name = make_config("dev", **REPO).frontend_github_token_secret
    assert app["OauthToken"] == f"{{{{resolve:secretsmanager:{secret_name}:SecretString:github-token::}}}}"
    assert "AccessToken" not in app


def test_la_branche_n_est_construite_que_par_le_cd_sans_apercu_de_pull_request():
    branch = single(frontend_template(), "AWS::Amplify::Branch")

    assert branch["BranchName"] == "master"
    assert branch["EnableAutoBuild"] is False  # build lancé par .github/workflows/cd.yml après cdk deploy
    assert branch["EnablePullRequestPreview"] is False  # sinon un site de plus par PR, sur l'API réelle
    assert branch["Stage"] == "DEVELOPMENT"


def test_la_branche_de_production_est_marquee_production():
    branch = single(frontend_template("prod", removal_policy_destroy=False), "AWS::Amplify::Branch")
    assert branch["Stage"] == "PRODUCTION"


# --------------------------------------------------------------------------------------------
# Protection par mot de passe
# --------------------------------------------------------------------------------------------
def test_mot_de_passe_genere_et_jamais_en_clair_quand_active():
    tpl = frontend_template(frontend_basic_auth=True)
    app = single(tpl, "AWS::Amplify::App")

    assert app["BasicAuthConfig"]["EnableBasicAuth"] is True
    assert "{{resolve:secretsmanager:" in json.dumps(app["BasicAuthConfig"]["Password"])
    assert len(tpl.find_resources("AWS::SecretsManager::Secret")) == 2  # mot de passe + secret de session Auth.js


def test_pas_de_mot_de_passe_par_defaut():
    tpl = frontend_template()

    assert single(tpl, "AWS::Amplify::App").get("BasicAuthConfig", {}).get("EnableBasicAuth", False) is False
    # Seul le secret de session d'Auth.js : pas de mot de passe HTTP Basic
    assert len(tpl.find_resources("AWS::SecretsManager::Secret")) == 1


# --------------------------------------------------------------------------------------------
# Moindre privilège : les rôles créés par le module n'ont aucune permission
# --------------------------------------------------------------------------------------------
def test_les_roles_amplify_n_ont_aucune_permission():
    tpl = frontend_template()

    assert tpl.find_resources("AWS::IAM::Policy") == {}
    assert tpl.find_resources("AWS::IAM::ManagedPolicy") == {}
    for role in tpl.find_resources("AWS::IAM::Role").values():
        assert "ManagedPolicyArns" not in role["Properties"]
        assert "Policies" not in role["Properties"]
