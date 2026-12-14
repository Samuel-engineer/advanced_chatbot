"""Accès de GitHub Actions à AWS pour le CD (OIDC, sans clé d'accès longue durée).

Déployée une seule fois à la main par environnement (`cdk deploy -c env=<env> -c cd=true <env>-CdStack`),
jamais par le pipeline lui-même : un rôle qui modifie sa propre stack pourrait s'enlever ses droits.
"""

from aws_cdk import CfnOutput, Duration, Stack, Tags, Token
from aws_cdk import aws_iam as iam
from constructs import Construct

from advanced_chatbot.nag import acknowledge
from config import AppConfig

GITHUB_OIDC_HOST = "token.actions.githubusercontent.com"
# Qualificatif par défaut de `cdk bootstrap` : il apparaît dans le nom des rôles créés par le bootstrap
CDK_BOOTSTRAP_QUALIFIER = "hnb659fds"
# Nom du rôle sans préfixe d'environnement. Le workflow CD reconstruit l'ARN à partir de ce nom :
# arn:aws:iam::<compte>:role/<env>-github-deploy (le changer impose de modifier .github/workflows/deploy.yml).
DEPLOY_ROLE_BASE_NAME = "github-deploy"


class CdStack(Stack):
    def __init__(self, scope: Construct, id: str, *, config: AppConfig, **kwargs) -> None:
        super().__init__(scope, id, **kwargs)
        cfg = config
        if not cfg.cd_repository:
            raise ValueError(f"cd_repository doit être renseigné pour créer la stack CD de '{cfg.env_name}'.")

        # Un compte AWS n'accepte qu'un fournisseur OIDC GitHub : un seul environnement par compte le crée
        if cfg.cd_create_oidc_provider:
            provider = iam.OidcProviderNative(
                self, "GithubOidcProvider", url=f"https://{GITHUB_OIDC_HOST}", client_ids=["sts.amazonaws.com"]
            )
        else:
            provider = iam.OidcProviderNative.from_oidc_provider_arn(
                self, "GithubOidcProvider", f"arn:aws:iam::{self.account}:oidc-provider/{GITHUB_OIDC_HOST}"
            )

        deploy_role = iam.Role(
            self,
            "GithubDeployRole",
            role_name=cfg.resource_name(DEPLOY_ROLE_BASE_NAME),
            description=f"Déploiement de '{cfg.env_name}' par GitHub Actions ({cfg.cd_repository})",
            # Seuls les jobs du dépôt qui déclarent l'environnement GitHub du même nom peuvent l'assumer :
            # ni une autre branche sans cet environnement, ni un autre dépôt, ni un autre environnement.
            assumed_by=iam.OpenIdConnectPrincipal(
                provider,
                conditions={
                    "StringEquals": {
                        f"{GITHUB_OIDC_HOST}:aud": "sts.amazonaws.com",
                        f"{GITHUB_OIDC_HOST}:sub": f"repo:{cfg.cd_repository}:environment:{cfg.env_name}",
                    }
                },
            ),
            max_session_duration=Duration.hours(1),
        )

        # 1. Déploiement CDK : uniquement via les rôles créés par `cdk bootstrap` (déploiement, publication
        #    des assets, lecture du contexte). C'est le modèle recommandé pour un pipeline CDK.
        bootstrap_roles = (
            f"arn:aws:iam::{self.account}:role/cdk-{CDK_BOOTSTRAP_QUALIFIER}-*-{self.account}-{self.region}"
        )
        deploy_role.add_to_policy(iam.PolicyStatement(actions=["sts:AssumeRole"], resources=[bootstrap_roles]))
        # 2. Build du frontend après le déploiement, et suivi de son résultat
        amplify_jobs = f"arn:aws:amplify:{self.region}:{self.account}:apps/*/branches/*/jobs/*"
        deploy_role.add_to_policy(
            iam.PolicyStatement(actions=["amplify:StartJob", "amplify:GetJob"], resources=[amplify_jobs])
        )

        # 3. Lire l'URL du frontend déjà déployé, avant `cdk deploy`, pour l'autoriser dans Cognito (auth_site_urls)
        frontend_stack = (
            f"arn:aws:cloudformation:{self.region}:{self.account}:stack/{cfg.resource_name('FrontendStack')}/*"
        )
        deploy_role.add_to_policy(
            iam.PolicyStatement(actions=["cloudformation:DescribeStacks"], resources=[frontend_stack])
        )

        default_policy = deploy_role.node.find_child("DefaultPolicy")
        acknowledge(
            default_policy,
            f"AwsSolutions-IAM5[Resource::{self._nag_resource(bootstrap_roles)}]",
            "Rôles créés par `cdk bootstrap` dans ce compte et cette région uniquement (déploiement, assets, lookup).",
        )
        acknowledge(
            default_policy,
            f"AwsSolutions-IAM5[Resource::{self._nag_resource(amplify_jobs)}]",
            "L'identifiant de l'app Amplify n'existe qu'après le déploiement du frontend, postérieur à cette stack. "
            "Limité à StartJob et GetJob, sans droit de modification de l'application.",
        )

        acknowledge(
            default_policy,
            f"AwsSolutions-IAM5[Resource::{self._nag_resource(frontend_stack)}]",
            "Le suffixe de l'identifiant d'une stack CloudFormation est généré à sa création. Lecture seule "
            "(DescribeStacks), limitée à la stack frontend de cet environnement.",
        )

        Tags.of(self).add("Stack", "cd")
        # Pour vérification seulement : le workflow construit cet ARN lui-même
        CfnOutput(self, "DeployRoleArn", value=deploy_role.role_arn)

    def _nag_resource(self, arn: str) -> str:
        """Forme sous laquelle cdk-nag affiche une ressource : compte et région non résolus deviennent des pseudo-paramètres."""
        if Token.is_unresolved(self.account):
            arn = arn.replace(self.account, "<AWS::AccountId>")
        if Token.is_unresolved(self.region):
            arn = arn.replace(self.region, "<AWS::Region>")
        return arn
