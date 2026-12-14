"""Création des stacks d'un environnement. Utilisée par app.py et par les tests, pour qu'ils ne divergent pas."""

import aws_cdk as cdk

from advanced_chatbot.api_stack import ApiStack
from advanced_chatbot.auth_stack import AuthStack
from advanced_chatbot.cd_stack import CdStack
from advanced_chatbot.finops_stack import FinOpsStack
from advanced_chatbot.frontend_stack import FrontendStack
from config import AppConfig


def create_stacks(app: cdk.App, cfg: AppConfig, *, include_cd: bool = False) -> dict[str, cdk.Stack]:
    """Stacks applicatives de l'environnement. `include_cd` ajoute la stack d'accès GitHub Actions, déployée à la
    main une seule fois : elle est exclue par défaut pour que `cdk deploy --all` du pipeline ne la modifie jamais."""
    env = cdk.Environment(account=cfg.aws_account, region=cfg.aws_region)
    # Ordre des dépendances : auth -> api -> frontend (l'auth ne dépend de personne, ce qui évite tout cycle)
    auth = AuthStack(app, cfg.resource_name("AuthStack"), env=env, config=cfg)
    stacks: dict[str, cdk.Stack] = {
        "finops": FinOpsStack(app, cfg.resource_name("FinOpsStack"), env=env, config=cfg),
        "auth": auth,
        "api": ApiStack(
            app,
            cfg.resource_name("ApiStack"),
            env=env,
            config=cfg,
            jwt_issuer=auth.issuer,
            jwt_audience=auth.client_id,
        ),
    }
    # Le frontend n'est déployé que pour les environnements dont le dépôt GitHub est renseigné
    if cfg.frontend_enabled:
        stacks["frontend"] = FrontendStack(
            app,
            cfg.resource_name("FrontendStack"),
            env=env,
            config=cfg,
            api_url=stacks["api"].chat_url,
            auth_issuer=auth.issuer,
            auth_client_id=auth.client_id,
            auth_domain_url=auth.domain_url,
        )
    if include_cd:
        stacks["cd"] = CdStack(app, cfg.resource_name("CdStack"), env=env, config=cfg)
    return stacks
