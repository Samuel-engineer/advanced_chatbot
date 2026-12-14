"""Authentification des utilisateurs : Cognito (User Pool, Managed Login, client OAuth pour Auth.js).

Cette stack ne dépend d'aucune autre : l'API (authorizer JWT) et le frontend lisent ses sorties.
Le client est public (pas de secret) : Auth.js s'authentifie avec le code d'autorisation + PKCE.
"""

from aws_cdk import Annotations, CfnOutput, Duration, Stack, Tags
from aws_cdk import aws_cognito as cognito
from constructs import Construct

from advanced_chatbot.nag import acknowledge
from config import AppConfig

LOCAL_SITE_URL = "http://localhost:3000"
# Cognito exige au moins une URL de callback. Tant que auth_site_urls est vide (premier déploiement, avant que l'URL
# Amplify soit connue), on met une adresse non résolvable : la connexion est impossible, mais rien n'est exposé.
PLACEHOLDER_SITE_URL = "https://site-non-configure.invalid"
# Chemin du callback OAuth d'Auth.js, avec le provider "cognito" (app/api/auth/[...nextauth])
CALLBACK_PATH = "/api/auth/callback/cognito"


class AuthStack(Stack):
    def __init__(self, scope: Construct, id: str, *, config: AppConfig, **kwargs) -> None:
        super().__init__(scope, id, **kwargs)
        cfg = config

        site_urls = list(cfg.auth_site_urls)
        if cfg.env_name != "prod":
            site_urls.append(LOCAL_SITE_URL)  # développement local contre l'environnement déployé
        if not site_urls:
            site_urls.append(PLACEHOLDER_SITE_URL)
            Annotations.of(self).add_warning(
                "auth_site_urls est vide : aucune connexion possible tant que l'URL du site n'est pas renseignée."
            )
        callback_urls = [f"{url}{CALLBACK_PATH}" for url in site_urls]

        # 1. User Pool
        user_pool = cognito.UserPool(
            self,
            "UserPool",
            user_pool_name=cfg.resource_name("chatbot-users"),
            self_sign_up_enabled=cfg.auth_self_sign_up,
            sign_in_aliases=cognito.SignInAliases(email=True),
            sign_in_case_sensitive=False,
            auto_verify=cognito.AutoVerifiedAttrs(email=True),
            standard_attributes=cognito.StandardAttributes(
                email=cognito.StandardAttribute(required=True, mutable=True)
            ),
            password_policy=cognito.PasswordPolicy(
                min_length=12,
                require_lowercase=True,
                require_uppercase=True,
                require_digits=True,
                require_symbols=True,
            ),
            mfa=cognito.Mfa.OPTIONAL,
            mfa_second_factor=cognito.MfaSecondFactor(otp=True, sms=False),  # TOTP : pas de coût SMS
            account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
            # Le Managed Login exige le plan Essentials (ou Plus)
            feature_plan=cognito.FeaturePlan.ESSENTIALS,
            deletion_protection=not cfg.removal_policy_destroy,
            removal_policy=cfg.removal_policy,
        )
        acknowledge(
            user_pool,
            "AwsSolutions-COG8",
            "Le plan Plus (protection contre les menaces) est payant et disproportionné pour ce projet. Mesures en "
            "place : mot de passe de 12 caractères, MFA TOTP disponible, throttling de l'API, jeton vérifié par "
            "API Gateway avant toute invocation.",
        )
        acknowledge(
            user_pool,
            "AwsSolutions-COG2",
            "MFA proposé (TOTP) mais non imposé : le chatbot ne manipule pas de données sensibles. "
            "À passer en Mfa.REQUIRED si l'usage change.",
        )
        # 2. Domaine Cognito avec le Managed Login. Le préfixe est unique par région : on y met l'environnement
        # et le compte pour que dev et prod ne se heurtent pas.
        domain = user_pool.add_domain(
            "CognitoDomain",
            cognito_domain=cognito.CognitoDomainOptions(domain_prefix=f"{cfg.resource_name('chatbot')}-sam1"),
            managed_login_version=cognito.ManagedLoginVersion.NEWER_MANAGED_LOGIN,
        )

        # 3. Client OAuth du frontend Next.js (Auth.js, côté serveur). Public + PKCE : aucun secret à stocker.
        client = user_pool.add_client(
            "WebClient",
            user_pool_client_name=cfg.resource_name("chatbot-web"),
            generate_secret=False,
            supported_identity_providers=[cognito.UserPoolClientIdentityProvider.COGNITO],
            prevent_user_existence_errors=True,
            enable_token_revocation=True,
            access_token_validity=Duration.hours(1),
            id_token_validity=Duration.hours(1),
            refresh_token_validity=Duration.days(30),
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, cognito.OAuthScope.PROFILE],
                callback_urls=callback_urls,
                logout_urls=site_urls,
            ),
        )

        # 4. Style par défaut du Managed Login (sans ce branding, la page de connexion n'est pas servie)
        cognito.CfnManagedLoginBranding(
            self,
            "ManagedLoginBranding",
            user_pool_id=user_pool.user_pool_id,
            client_id=client.user_pool_client_id,
            use_cognito_provided_values=True,
        )

        # Valeurs lues par ApiStack (authorizer JWT) et, plus tard, par le frontend (Auth.js)
        self.user_pool = user_pool
        self.client = client
        # ProviderURL contient déjà le schéma : https://cognito-idp.<région>.amazonaws.com/<userPoolId>
        self.issuer = user_pool.user_pool_provider_url
        self.client_id = client.user_pool_client_id
        self.domain_url = domain.base_url()  # https://<préfixe>.auth.<région>.amazoncognito.com

        Tags.of(self).add("Stack", "auth")
        CfnOutput(self, "UserPoolId", value=user_pool.user_pool_id)
        CfnOutput(self, "ClientId", value=client.user_pool_client_id)
        CfnOutput(self, "Issuer", value=self.issuer)  # AUTH_COGNITO_ISSUER d'Auth.js
        CfnOutput(self, "DomainUrl", value=self.domain_url)  # AUTH_COGNITO_DOMAIN d'Auth.js
        CfnOutput(self, "LoginUrl", value=domain.sign_in_url(client, redirect_uri=callback_urls[0]))
