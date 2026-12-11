from aws_cdk import (
    Duration,
    Stack,
)
from aws_cdk import aws_budgets as budgets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import custom_resources as cr
from constructs import Construct

from advanced_chatbot.nag import acknowledge
from config import PROJECT_TAG, AppConfig


class FinOpsStack(Stack):
    def __init__(self, scope: Construct, id: str, config: AppConfig, **kwargs) -> None:
        super().__init__(scope, id, **kwargs)

        cfg = config

        # 1. Budgets AWS (alertes email : 80 % réel, 90 % prévu, 100 % réel)
        # Budget A : appels aux modèles, filtré par service de facturation.
        # Les modèles tiers (ex: Claude) sont facturés sous leur propre nom de service,
        # d'où la liste configurable. Les lignes Bedrock ne portent pas de tag de coût.
        self._create_budget(
            "BedrockModelsBudget",
            name=cfg.resource_name("budget-bedrock-models"),
            amount=cfg.monthly_budget_usd,
            cost_filters={"Service": cfg.bedrock_cost_services},
            email=cfg.alert_email,
        )
        # Budget B : infrastructure (Lambda, API Gateway, CloudWatch, S3, KMS, SNS), filtré par tag.
        # Prérequis : activer le tag "Project" comme "cost allocation tag" dans la console
        # Billing (effet sous ~24 h). Sans cela, ce budget reste à 0 USD.
        self._create_budget(
            "BedrockInfraBudget",
            name=cfg.resource_name("budget-bedrock-infra"),
            amount=cfg.infra_budget_usd,
            cost_filters={"TagKeyValue": [f"user:Project${PROJECT_TAG}"]},
            email=cfg.alert_email,
        )

        # 2. Groupe de logs CloudWatch pour les invocations Bedrock
        bedrock_log_group = logs.LogGroup(
            self,
            "BedrockInvocationLogs",
            log_group_name=f"/aws/bedrock/{cfg.env_name}/invocations",
            retention=cfg.cw_retention,
            removal_policy=cfg.removal_policy,
        )

        # 3. Rôle IAM assumé par Bedrock pour écrire dans CloudWatch Logs
        logging_role = iam.Role(
            self,
            "BedrockLoggingRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock:{self.region}:{self.account}:*"},
                },
            ),
        )

        # Policy explicite (évite le piège de DefaultPolicy et permet une dépendance propre)
        logging_policy = iam.Policy(
            self,
            "BedrockLoggingPolicy",
            statements=[
                iam.PolicyStatement(
                    effect=iam.Effect.ALLOW,
                    actions=[
                        "logs:CreateLogStream",
                        "logs:PutLogEvents",
                    ],
                    resources=[f"{bedrock_log_group.log_group_arn}:*"],
                )
            ],
        )
        logging_policy.attach_to_role(logging_role)

        # 4. Clé KMS + Bucket S3 pour l'archivage et les payloads > 256 Ko
        log_key = kms.Key(
            self,
            "BedrockInvocationLogKey",
            enable_key_rotation=True,
            removal_policy=cfg.removal_policy,
        )

        log_key.add_to_resource_policy(
            iam.PolicyStatement(
                principals=[iam.ServicePrincipal("bedrock.amazonaws.com")],
                actions=["kms:GenerateDataKey*", "kms:Decrypt"],
                resources=["*"],
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock:{self.region}:{self.account}:*"},
                },
            )
        )

        bedrock_log_bucket = s3.Bucket(
            self,
            "BedrockInvocationLogBucket",
            removal_policy=cfg.removal_policy,
            auto_delete_objects=cfg.removal_policy_destroy,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.KMS,
            encryption_key=log_key,
            enforce_ssl=True,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="ExpireLogs",
                    expiration=Duration.days(7),
                )
            ],
        )

        # Autorise Bedrock sur les DEUX préfixes S3 (bedrock-logs/ ET bedrock-large-logs/)
        bedrock_log_bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="AllowBedrockLoggingOnlyFromAccount",
                principals=[iam.ServicePrincipal("bedrock.amazonaws.com")],
                actions=["s3:PutObject"],
                resources=[
                    f"{bedrock_log_bucket.bucket_arn}/bedrock-logs/*",
                    f"{bedrock_log_bucket.bucket_arn}/bedrock-large-logs/*",
                ],
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock:{self.region}:{self.account}:*"},
                },
            )
        )

        # 5. Configuration partagée entre on_create et on_update
        logging_parameters = {
            "loggingConfig": {
                "s3Config": {
                    "bucketName": bedrock_log_bucket.bucket_name,
                    "keyPrefix": "bedrock-logs/",
                },
                "cloudWatchConfig": {
                    "logGroupName": bedrock_log_group.log_group_name,
                    "roleArn": logging_role.role_arn,
                    "largeDataDeliveryS3Config": {
                        "bucketName": bedrock_log_bucket.bucket_name,
                        "keyPrefix": "bedrock-large-logs/",
                    },
                },
                "textDataDeliveryEnabled": True,
                "imageDataDeliveryEnabled": False,
                "embeddingDataDeliveryEnabled": False,
            }
        }

        custom_resource_policy = iam.PolicyStatement(
            actions=[
                "bedrock:PutModelInvocationLoggingConfiguration",
                "bedrock:GetModelInvocationLoggingConfiguration",
                "bedrock:DeleteModelInvocationLoggingConfiguration",
            ],
            resources=["*"],
        )

        pass_role_policy = iam.PolicyStatement(
            actions=["iam:PassRole"],
            resources=[logging_role.role_arn],
            conditions={"StringEquals": {"iam:PassedToService": "bedrock.amazonaws.com"}},
        )

        bedrock_logging_cr = cr.AwsCustomResource(
            self,
            "BedrockInvocationLogging",
            on_create=cr.AwsSdkCall(
                service="Bedrock",
                action="putModelInvocationLoggingConfiguration",
                parameters=logging_parameters,
                physical_resource_id=cr.PhysicalResourceId.of("BedrockModelInvocationLogging"),
            ),
            on_update=cr.AwsSdkCall(
                service="Bedrock",
                action="putModelInvocationLoggingConfiguration",
                parameters=logging_parameters,
                physical_resource_id=cr.PhysicalResourceId.of("BedrockModelInvocationLogging"),
            ),
            on_delete=cr.AwsSdkCall(
                service="Bedrock",
                action="deleteModelInvocationLoggingConfiguration",
            ),
            policy=cr.AwsCustomResourcePolicy.from_statements(
                [
                    custom_resource_policy,
                    pass_role_policy,
                ]
            ),
        )

        # 6. Dépendances sur bedrock_logging_cr (et NON sur logging_role)
        bedrock_logging_cr.node.add_dependency(bedrock_log_group)
        bedrock_logging_cr.node.add_dependency(bedrock_log_bucket)
        bedrock_logging_cr.node.add_dependency(logging_policy)

        # --- Acquittements cdk-nag (chacun justifié) ---
        acknowledge(
            logging_policy,
            f"AwsSolutions-IAM5[Resource::<{self.get_logical_id(bedrock_log_group.node.default_child)}.Arn>:*]",
            "Les noms de log streams sont générés par Bedrock : le joker est limité au log group des invocations.",
        )
        acknowledge(
            bedrock_logging_cr,
            "AwsSolutions-IAM5[Resource::*]",
            "Les actions Put/Get/DeleteModelInvocationLoggingConfiguration ne supportent pas les permissions "
            "au niveau ressource (configuration unique par compte et par région).",
        )
        acknowledge(
            bedrock_log_bucket,
            "AwsSolutions-S1",
            "Ce bucket reçoit déjà les logs d'invocation Bedrock : des logs d'accès sur un bucket de logs "
            "ajouteraient du coût et un second bucket à protéger sans gain notable. Accès tracé par CloudTrail.",
        )
        # La fonction et son rôle sont générés par la bibliothèque CDK (AwsCustomResource) et non configurables ici
        acknowledge(
            self,
            "AwsSolutions-IAM4[Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole]",
            "Rôle de la Lambda interne de AwsCustomResource, généré par la bibliothèque CDK.",
        )
        acknowledge(
            self,
            "AwsSolutions-L1",
            "Runtime de la Lambda interne de AwsCustomResource, choisi par la bibliothèque CDK.",
        )

    def _create_budget(
        self, construct_id: str, *, name: str, amount: float, cost_filters: dict, email: str
    ) -> budgets.CfnBudget:
        def notification(kind: str, threshold: int) -> budgets.CfnBudget.NotificationWithSubscribersProperty:
            return budgets.CfnBudget.NotificationWithSubscribersProperty(
                notification=budgets.CfnBudget.NotificationProperty(
                    notification_type=kind,
                    comparison_operator="GREATER_THAN",
                    threshold=threshold,
                    threshold_type="PERCENTAGE",
                ),
                subscribers=[budgets.CfnBudget.SubscriberProperty(subscription_type="EMAIL", address=email)],
            )

        return budgets.CfnBudget(
            self,
            construct_id,
            budget=budgets.CfnBudget.BudgetDataProperty(
                budget_name=name,
                budget_type="COST",
                time_unit="MONTHLY",
                budget_limit=budgets.CfnBudget.SpendProperty(amount=amount, unit="USD"),
                cost_filters=cost_filters,
            ),
            notifications_with_subscribers=[
                notification("ACTUAL", 80),
                notification("FORECASTED", 90),
                notification("ACTUAL", 100),
            ],
        )
