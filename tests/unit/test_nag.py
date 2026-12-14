"""cdk-nag : aucune règle AWS Solutions violée sans justification écrite.

`app.synth()` lève une exception dès qu'une règle est violée et non acquittée. Les acquittements (et leurs
raisons) vivent dans les stacks, au plus près des ressources concernées.
"""

import pytest

from tests.helpers import build_app, make_config

FRONTEND = {"frontend_repo_owner": "owner", "frontend_repo_name": "repo"}
CD = {"cd_repository": "owner/repo"}


@pytest.mark.parametrize(
    "overrides",
    [
        {"env_name": "dev"},
        {"env_name": "prod", "reserved_concurrency": 50, "enable_access_logs": True},
        {"env_name": "dev", "bedrock_model_id": "amazon.nova-lite-v1:0"},  # modèle direct, sans profil d'inférence
        {"env_name": "dev", **FRONTEND},
        {"env_name": "prod", "reserved_concurrency": 50, "enable_access_logs": True, **FRONTEND},
        {"env_name": "dev", "auth_site_urls": ["https://master.d1abc.amplifyapp.com"], "auth_self_sign_up": False},
        {"env_name": "dev", "frontend_basic_auth": True, **FRONTEND},
        {"env_name": "dev", **CD, "cd_create_oidc_provider": True},
        {"env_name": "dev", **CD},  # fournisseur OIDC importé
    ],
    ids=[
        "dev",
        "prod",
        "dev-modele-direct",
        "dev-frontend",
        "prod-frontend",
        "dev-auth-url",
        "dev-frontend-mot-de-passe",
        "dev-cd",
        "dev-cd-import",
    ],
)
def test_aucune_regle_cdk_nag_violee_sans_justification(overrides):
    app, _ = build_app(make_config(**overrides), nag=True, include_cd="cd_repository" in overrides)

    app.synth()  # lève une exception avec le détail des violations
