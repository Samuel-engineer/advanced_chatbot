"""Hébergement du frontend Next.js (dossier `frontend/`) avec AWS Amplify Hosting.

Le module `aws-amplify-alpha` est expérimental : son API peut changer entre deux versions de CDK.
Prérequis hors CDK : un secret Secrets Manager contenant un token GitHub (voir `config.frontend_github_token_secret`).
"""

from aws_cdk import CfnOutput, SecretValue, Stack, Tags
from aws_cdk import aws_amplify_alpha as amplify
from aws_cdk import aws_codebuild as codebuild
from constructs import Construct

from advanced_chatbot.nag import acknowledge
from config import AppConfig

# Dossier du frontend dans le dépôt (monorepo). Doit être identique dans `appRoot` du build spec
# et dans la variable AMPLIFY_MONOREPO_APP_ROOT.
APP_ROOT = "frontend"


class FrontendStack(Stack):
    def __init__(self, scope: Construct, id: str, *, config: AppConfig, api_url: str, **kwargs) -> None:
        super().__init__(scope, id, **kwargs)
        cfg = config

        # Build spec monorepo (appRoot). Les commandes s'exécutent dans le dossier `frontend/`.
        build_spec = codebuild.BuildSpec.from_object_to_yaml(
            {
                "version": 1,
                "applications": [
                    {
                        "appRoot": APP_ROOT,
                        "frontend": {
                            "phases": {
                                "preBuild": {
                                    "commands": [
                                        "nvm install 22",  # Next.js 16 exige Node >= 20.9
                                        "nvm use 22",
                                        "npm install -g pnpm@9",  # verrou pnpm-lock.yaml (lockfileVersion 9)
                                        "pnpm config set store-dir .pnpm-store",
                                        "pnpm install --frozen-lockfile",
                                    ]
                                },
                                "build": {
                                    "commands": [
                                        # Next.js côté serveur ne voit pas les variables Amplify par défaut :
                                        # on les écrit dans .env.production pour que la route /api/chat les lise.
                                        "env | grep -e CHAT_API_URL >> .env.production",
                                        "pnpm run build",
                                    ]
                                },
                            },
                            "artifacts": {"baseDirectory": ".next", "files": ["**/*"]},
                            "cache": {"paths": [".pnpm-store/**/*", ".next/cache/**/*"]},
                        },
                    }
                ],
            }
        )

        app = amplify.App(
            self,
            "FrontendApp",
            app_name=cfg.resource_name("chatbot-frontend"),
            description=f"Frontend du chatbot ({cfg.env_name})",
            source_code_provider=amplify.GitHubSourceCodeProvider(
                owner=cfg.frontend_repo_owner,
                repository=cfg.frontend_repo_name,
                # Résolu par CloudFormation au déploiement : la valeur n'apparaît jamais dans le template
                oauth_token=SecretValue.secrets_manager(
                    secret_id=cfg.frontend_github_token_secret, json_field="github-token"
                ),
            ),
            # WEB_COMPUTE : Next.js avec rendu serveur (route /api/chat). Avec WEB, Amplify traite le site comme
            # statique et exige un index.html dans baseDirectory (.next), qu'un build Next.js SSR ne produit pas.
            platform=amplify.Platform.WEB_COMPUTE,
            build_spec=build_spec,
            environment_variables={
                "AMPLIFY_MONOREPO_APP_ROOT": APP_ROOT,
                "CHAT_API_URL": api_url,
            },
            basic_auth=amplify.BasicAuth.from_generated_password("chatbot") if cfg.frontend_basic_auth else None,
        )

        branch = app.add_branch(
            "FrontendBranch",
            branch_name=cfg.frontend_branch,
            # Le build est lancé par le CD après `cdk deploy`, pour qu'il utilise toujours la CHAT_API_URL déployée.
            # Un build déclenché par le push partirait en parallèle, avant la mise à jour de l'API.
            auto_build=False,
            pull_request_preview=False,  # un aperçu par PR déploierait un site de plus pointant vers l'API réelle
            stage="PRODUCTION" if cfg.env_name == "prod" else "DEVELOPMENT",
        )

        if cfg.frontend_basic_auth:
            acknowledge(
                app.node.find_child("AppBasicAuth"),
                "AwsSolutions-SMG4",
                "Mot de passe HTTP Basic d'un site hors production, copié par Amplify dans la configuration de "
                "l'application : une rotation du secret ne mettrait pas le site à jour.",
            )

        Tags.of(self).add("Stack", "frontend")
        CfnOutput(self, "FrontendUrl", value=f"https://{branch.branch_name.replace('/', '-')}.{app.default_domain}")
        CfnOutput(self, "AmplifyAppId", value=app.app_id)
        CfnOutput(self, "AmplifyBranchName", value=branch.branch_name)  # lu par le CD (.github/workflows/cd.yml)
