from typing import Literal

from aws_cdk import RemovalPolicy
from aws_cdk import aws_logs as logs
from pydantic import EmailStr, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Tag de coût appliqué à toutes les ressources (utilisé aussi par le filtre du budget)
PROJECT_TAG = "BedrockChat"

# Valeurs de rétention CloudWatch Logs acceptées (jours -> enum CDK)
_RETENTION_BY_DAYS = {
    1: logs.RetentionDays.ONE_DAY,
    3: logs.RetentionDays.THREE_DAYS,
    5: logs.RetentionDays.FIVE_DAYS,
    7: logs.RetentionDays.ONE_WEEK,
    14: logs.RetentionDays.TWO_WEEKS,
    30: logs.RetentionDays.ONE_MONTH,
    60: logs.RetentionDays.TWO_MONTHS,
    90: logs.RetentionDays.THREE_MONTHS,
    120: logs.RetentionDays.FOUR_MONTHS,
    150: logs.RetentionDays.FIVE_MONTHS,
    180: logs.RetentionDays.SIX_MONTHS,
    365: logs.RetentionDays.ONE_YEAR,
}


class AppConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="APP_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Environnement & AWS
    env_name: Literal["dev", "prod"]
    aws_region: str = "us-east-1"
    aws_account: str | None = None

    # Observabilité & Logs
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_retention_days: int = Field(default=7, ge=1, le=365)
    enable_access_logs: bool = False
    enable_bedrock_cw_logging: bool = True

    # Fiabilité & FinOps
    reserved_concurrency: int | None = Field(default=None, ge=10, le=500)
    monthly_budget_usd: float = Field(default=5.0, gt=0)  # modèles Bedrock
    infra_budget_usd: float = Field(default=2.0, gt=0)  # Lambda, API Gateway, CloudWatch, S3...
    # Noms de service de facturation à suivre pour le budget des modèles (vérifier dans Cost Explorer)
    bedrock_cost_services: list[str] = Field(
        default_factory=lambda: [
            "Amazon Bedrock",
            "Claude 3.5 Sonnet (Amazon Bedrock Edition)",
        ]
    )
    # Seuil de l'alarme de consommation de tokens (somme sur 1 heure)
    max_tokens_per_hour: int = Field(default=200_000, gt=0)
    # Historique de conversation (DynamoDB)
    session_ttl_hours: int = Field(default=24, ge=1, le=720)  # durée de conservation d'un message
    history_max_messages: int = Field(default=10, ge=2, le=50)  # messages renvoyés au modèle
    alert_email: EmailStr

    # Bedrock
    bedrock_model_id: str = Field(min_length=5)

    # Frontend (AWS Amplify Hosting). La stack n'est créée que si le dépôt GitHub est renseigné.
    frontend_repo_owner: str | None = None
    frontend_repo_name: str | None = None
    frontend_branch: str = "master"  # branche déployée par cet environnement
    # Nom du secret Secrets Manager qui contient un token GitHub (classic, scope "repo"), créé à la main
    frontend_github_token_secret: str = "advancedChatbotGithubToken"  # noqa: S105 (nom du secret, pas sa valeur)
    frontend_basic_auth: bool = False  # protège le site par mot de passe (utile hors production)

    # Authentification (Cognito). URLs du site autorisées à recevoir la redirection de connexion, sans slash final
    # (ex: ["https://master.d1abc.amplifyapp.com"]). L'URL Amplify n'est connue qu'après le premier déploiement du
    # frontend : la renseigner ensuite, puis redéployer. http://localhost:3000 est ajouté automatiquement hors prod.
    auth_site_urls: list[str] = Field(default_factory=list)
    auth_self_sign_up: bool = True  # False : seuls les comptes créés par un administrateur peuvent se connecter

    @field_validator("auth_site_urls")
    @classmethod
    def valid_auth_site_urls(cls, urls: list[str]) -> list[str]:
        for url in urls:
            if not url.startswith("https://") or url.endswith("/"):
                raise ValueError(f"auth_site_urls : '{url}' doit commencer par https:// et ne pas finir par '/'.")
        return urls

    # CD (GitHub Actions -> AWS par OIDC). La stack CD n'est créée qu'avec `cdk deploy -c cd=true`.
    # Dépôt tel qu'il apparaît dans le `sub` du jeton OIDC GitHub, comparé à l'identique (casse comprise) :
    # - format classique : "owner/repo" ;
    # - format immuable, par défaut pour les dépôts récents : "owner@<id propriétaire>/repo@<id dépôt>".
    # Le diagnostic du workflow CD affiche le `sub` réel en cas d'échec de connexion.
    cd_repository: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]+(@\d+)?/[A-Za-z0-9_.-]+(@\d+)?$")
    # Un compte AWS n'accepte qu'un seul fournisseur OIDC GitHub : True pour un seul environnement par compte.
    # Ne jamais passer de True à False sur une stack déjà déployée : CloudFormation SUPPRIMERAIT le fournisseur.
    cd_create_oidc_provider: bool = False

    # Cycle de vie des ressources (S3, Logs, KMS)
    removal_policy_destroy: bool = True

    @field_validator("removal_policy_destroy")
    @classmethod
    def forbid_destroy_in_prod(cls, v: bool, info) -> bool:
        if info.data.get("env_name") == "prod" and v is True:
            raise ValueError("removal_policy_destroy doit être False en production.")
        return v

    @model_validator(mode="after")
    def frontend_repo_is_complete(self):
        if bool(self.frontend_repo_owner) != bool(self.frontend_repo_name):
            raise ValueError("frontend_repo_owner et frontend_repo_name doivent être renseignés ensemble.")
        return self

    @property
    def frontend_enabled(self) -> bool:
        return bool(self.frontend_repo_owner and self.frontend_repo_name)

    @property
    def removal_policy(self) -> RemovalPolicy:
        return RemovalPolicy.DESTROY if self.removal_policy_destroy else RemovalPolicy.RETAIN

    @field_validator("log_retention_days")
    @classmethod
    def valid_retention(cls, v: int) -> int:
        if v not in _RETENTION_BY_DAYS:
            raise ValueError(f"log_retention_days doit être l'une de ces valeurs : {sorted(_RETENTION_BY_DAYS)}")
        return v

    @property
    def cw_retention(self) -> logs.RetentionDays:
        return _RETENTION_BY_DAYS[self.log_retention_days]

    @property
    def is_inference_profile(self) -> bool:
        """True si bedrock_model_id est un profil d'inférence inter-régions (eu., us., apac., global.)."""
        return self.bedrock_model_id.split(".", 1)[0] in {"eu", "us", "apac", "us-gov", "global"}

    def resource_name(self, base_name: str) -> str:
        """Génère un nom préfixé par l'environnement (ex: prod-bedrock-chat)."""
        return f"{self.env_name}-{base_name}"


def load_config(app) -> AppConfig:
    """Charge la config depuis le contexte CDK (-c env=...) + variables d'environnement."""
    target_env = app.node.try_get_context("env") or "dev"
    all_envs = app.node.try_get_context("environments") or {}

    if target_env not in all_envs:
        valid = ", ".join(all_envs.keys())
        raise ValueError(f"Environnement '{target_env}' inconnu. Valeurs valides : {valid}")

    env_values = all_envs[target_env]
    # Les variables d'env (APP_...) priment automatiquement sur les valeurs de cdk.json
    return AppConfig(**env_values)
