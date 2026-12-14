"""Authentification : User Pool Cognito, client OAuth et authorizer JWT de l'API."""

import pytest
from aws_cdk import assertions

from tests.helpers import build_app, make_config, template

SITE = "https://master.d1abc.amplifyapp.com"


@pytest.fixture(scope="module")
def stacks():
    _, built = build_app(make_config("dev", auth_site_urls=[SITE]), make_config("prod", enable_access_logs=True))
    return built


def test_le_client_est_public_avec_code_d_autorisation_et_callbacks_exacts(stacks):
    template(stacks["dev-auth"]).has_resource_properties(
        "AWS::Cognito::UserPoolClient",
        {
            "GenerateSecret": False,
            "AllowedOAuthFlows": ["code"],
            "AllowedOAuthFlowsUserPoolClient": True,
            "CallbackURLs": [f"{SITE}/api/auth/callback/cognito", "http://localhost:3000/api/auth/callback/cognito"],
            "LogoutURLs": [SITE, "http://localhost:3000"],
            "PreventUserExistenceErrors": "ENABLED",
        },
    )


def test_pas_de_localhost_en_production(stacks):
    client = next(iter(template(stacks["prod-auth"]).find_resources("AWS::Cognito::UserPoolClient").values()))
    assert not any("localhost" in url for url in client["Properties"].get("CallbackURLs", []))


def test_user_pool_protege_en_prod_et_jetable_en_dev(stacks):
    dev = next(iter(template(stacks["dev-auth"]).find_resources("AWS::Cognito::UserPool").values()))
    prod = next(iter(template(stacks["prod-auth"]).find_resources("AWS::Cognito::UserPool").values()))
    assert dev["DeletionPolicy"] == "Delete"
    assert prod["DeletionPolicy"] == "Retain"
    assert prod["Properties"]["DeletionProtection"] == "ACTIVE"


def test_prefixes_de_domaine_distincts_entre_environnements(stacks):
    def prefix(name):
        domain = next(iter(template(stacks[name]).find_resources("AWS::Cognito::UserPoolDomain").values()))
        return domain["Properties"]["Domain"]

    assert prefix("dev-auth") != prefix("prod-auth")


@pytest.mark.parametrize("env_name", ["dev", "prod"])
def test_la_route_chat_exige_un_jeton_jwt(stacks, env_name):
    tpl = template(stacks[f"{env_name}-api"])
    tpl.has_resource_properties("AWS::ApiGatewayV2::Authorizer", {"AuthorizerType": "JWT"})
    route = next(iter(tpl.find_resources("AWS::ApiGatewayV2::Route").values()))
    assert route["Properties"]["AuthorizationType"] == "JWT"
    assert "AuthorizerId" in route["Properties"]


def test_l_emetteur_est_l_url_du_fournisseur_sans_schema_ajoute(stacks):
    """ProviderURL commence déjà par https:// : y ajouter un schéma donne un issuer refusé par API Gateway."""
    issuer = template(stacks["dev-auth"]).to_json()["Outputs"]["Issuer"]["Value"]
    assert "Fn::Join" not in issuer
    assert issuer["Fn::GetAtt"][1] == "ProviderURL"


def test_l_authorizer_verifie_l_emetteur_et_le_client(stacks):
    template(stacks["dev-api"]).has_resource_properties(
        "AWS::ApiGatewayV2::Authorizer",
        {
            "JwtConfiguration": {
                "Issuer": assertions.Match.any_value(),
                "Audience": assertions.Match.any_value(),
            },
            "IdentitySource": ["$request.header.Authorization"],
        },
    )


@pytest.mark.parametrize("url", ["http://exemple.com", f"{SITE}/"])
def test_auth_site_urls_refuse_les_urls_invalides(url):
    with pytest.raises(ValueError, match="auth_site_urls"):
        make_config("dev", auth_site_urls=[url])
