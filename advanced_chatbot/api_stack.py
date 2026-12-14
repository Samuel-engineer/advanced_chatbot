import hashlib
import json

from aws_cdk import (
    CfnOutput,
    Duration,
    Stack,
    Tags,
)
from aws_cdk import aws_apigatewayv2 as apigwv2
from aws_cdk import aws_apigatewayv2_authorizers as authorizers
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_bedrock as bedrock
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as _lambda
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subs
from constructs import Construct

from advanced_chatbot.nag import acknowledge
from config import AppConfig


class ApiStack(Stack):
    def __init__(
        self, scope: Construct, id: str, config: AppConfig, *, jwt_issuer: str, jwt_audience: str, **kwargs
    ) -> None:
        super().__init__(scope, id, **kwargs)
        cfg = config

        # 1. Bedrock Prompt Management (prompt CHAT : message système uniquement).
        #    L'historique et la question de l'utilisateur sont ajoutés à l'appel (champ `messages`).
        #    Le champ `messages` du prompt est obligatoire : on y met un échange d'accueil fixe,
        #    ce qui garde l'alternance user/assistant quand l'historique est ajouté derrière.
        system_prompt = "Tu es un assistant technique concis. Réponds en français."
        greeting = ("Bonjour.", "Bonjour, comment puis-je vous aider ?")
        prompt = bedrock.CfnPrompt(
            self,
            "ChatbotPrompt",
            name=cfg.resource_name("chatbot-assistant-prompt"),
            description="Prompt système pour l'API chatbot",
            default_variant="default",
            variants=[
                bedrock.CfnPrompt.PromptVariantProperty(
                    name="default",
                    template_type="CHAT",
                    model_id=cfg.bedrock_model_id,
                    inference_configuration=bedrock.CfnPrompt.PromptInferenceConfigurationProperty(
                        text=bedrock.CfnPrompt.PromptModelInferenceConfigurationProperty(
                            max_tokens=500,
                            temperature=0.3,
                        )
                    ),
                    template_configuration=bedrock.CfnPrompt.PromptTemplateConfigurationProperty(
                        chat=bedrock.CfnPrompt.ChatPromptTemplateConfigurationProperty(
                            system=[bedrock.CfnPrompt.SystemContentBlockProperty(text=system_prompt)],
                            messages=[
                                bedrock.CfnPrompt.MessageProperty(
                                    role="user",
                                    content=[bedrock.CfnPrompt.ContentBlockProperty(text=greeting[0])],
                                ),
                                bedrock.CfnPrompt.MessageProperty(
                                    role="assistant",
                                    content=[bedrock.CfnPrompt.ContentBlockProperty(text=greeting[1])],
                                ),
                            ],
                        )
                    ),
                )
            ],
        )

        # Une version de prompt est figée : CloudFormation n'en crée pas de nouvelle quand le texte
        # change. L'identifiant dépend donc du contenu, ce qui force la création d'une nouvelle version.
        prompt_hash = hashlib.sha256(json.dumps([system_prompt, greeting, cfg.bedrock_model_id]).encode()).hexdigest()[
            :8
        ]
        prompt_version = bedrock.CfnPromptVersion(
            self,
            f"ChatbotPromptVersion{prompt_hash}",
            prompt_arn=prompt.attr_arn,
            description=f"Version {prompt_hash}",
        )
        guardrail = bedrock.CfnGuardrail(
            self,
            "ChatGuardrail",
            name=cfg.resource_name("bedrock-chat-guardrail"),
            blocked_input_messaging="Votre requête contient du contenu non autorisé ou dépasse les limites de sécurité.",
            blocked_outputs_messaging="Je ne peux pas fournir cette réponse conformément aux règles de sécurité.",
            # Protection contre les prompt injections et contenus toxiques
            content_policy_config=bedrock.CfnGuardrail.ContentPolicyConfigProperty(
                filters_config=[
                    bedrock.CfnGuardrail.ContentFilterConfigProperty(
                        type="PROMPT_ATTACK",
                        input_strength="HIGH",
                        output_strength="NONE",
                        input_modalities=["TEXT"],
                        output_modalities=["TEXT"],
                    ),
                    bedrock.CfnGuardrail.ContentFilterConfigProperty(
                        type="HATE",
                        input_strength="HIGH",
                        output_strength="HIGH",
                        input_modalities=["TEXT"],
                        output_modalities=["TEXT"],
                    ),
                    bedrock.CfnGuardrail.ContentFilterConfigProperty(
                        type="MISCONDUCT",
                        input_strength="HIGH",
                        output_strength="HIGH",
                        input_modalities=["TEXT"],
                        output_modalities=["TEXT"],
                    ),
                    bedrock.CfnGuardrail.ContentFilterConfigProperty(
                        type="SEXUAL",
                        input_strength="HIGH",
                        output_strength="HIGH",
                        input_modalities=["TEXT"],
                        output_modalities=["TEXT"],
                    ),
                    bedrock.CfnGuardrail.ContentFilterConfigProperty(
                        type="VIOLENCE",
                        input_strength="HIGH",
                        output_strength="HIGH",
                        input_modalities=["TEXT"],
                        output_modalities=["TEXT"],
                    ),
                    bedrock.CfnGuardrail.ContentFilterConfigProperty(
                        type="INSULTS",
                        input_strength="HIGH",
                        output_strength="HIGH",
                        input_modalities=["TEXT"],
                        output_modalities=["TEXT"],
                    ),
                ]
            ),
            # Masquage / blocage des données personnelles (PII)
            sensitive_information_policy_config=bedrock.CfnGuardrail.SensitiveInformationPolicyConfigProperty(
                pii_entities_config=[
                    bedrock.CfnGuardrail.PiiEntityConfigProperty(type="EMAIL", action="ANONYMIZE"),
                    bedrock.CfnGuardrail.PiiEntityConfigProperty(type="PHONE", action="ANONYMIZE"),
                    bedrock.CfnGuardrail.PiiEntityConfigProperty(type="CREDIT_DEBIT_CARD_NUMBER", action="BLOCK"),
                ]
            ),
        )

        guardrail_version = bedrock.CfnGuardrailVersion(
            self,
            "ChatGuardrailVersionV1",
            guardrail_identifier=guardrail.attr_guardrail_id,
        )

        # 2. Rôle IAM au moindre privilège
        lambda_role = iam.Role(
            self,
            "ChatbotLambdaRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        )

        # Permission restreinte à un seul modèle et à la v1 du prompt
        if cfg.is_inference_profile:
            # Profil inter-régions (ex: eu.anthropic...) : il faut le profil ET le modèle
            # de base dans chaque région de destination du profil.
            base_model_id = cfg.bedrock_model_id.split(".", 1)[1]
            invoke_resources = [
                f"arn:aws:bedrock:{self.region}:{self.account}:inference-profile/{cfg.bedrock_model_id}",
                f"arn:aws:bedrock:*::foundation-model/{base_model_id}",
            ]
        else:
            invoke_resources = [f"arn:aws:bedrock:{self.region}::foundation-model/{cfg.bedrock_model_id}"]
        lambda_role.add_to_policy(
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel"],
                resources=invoke_resources,
            )
        )

        lambda_role.add_to_policy(
            iam.PolicyStatement(
                actions=["bedrock:GetPrompt", "bedrock:RenderPrompt"],
                resources=[
                    prompt.attr_arn,
                    f"{prompt.attr_arn}:*",
                ],
            )
        )

        lambda_role.add_to_policy(
            iam.PolicyStatement(
                actions=["bedrock:ApplyGuardrail"],
                resources=[guardrail.attr_guardrail_arn],
            )
        )

        # Historique des conversations : un élément par message, supprimé automatiquement par le TTL
        history_table = dynamodb.Table(
            self,
            "ChatHistoryTable",
            table_name=cfg.resource_name("chat-history"),
            partition_key=dynamodb.Attribute(name="session_id", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="sk", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute="expires_at",
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=cfg.env_name == "prod",
            ),
            deletion_protection=not cfg.removal_policy_destroy,
            removal_policy=cfg.removal_policy,
        )
        # Lecture (Query) et écriture (PutItem via TransactWriteItems) uniquement
        lambda_role.add_to_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query", "dynamodb:PutItem"],
                resources=[history_table.table_arn],
            )
        )

        powertools_layer = _lambda.LayerVersion.from_layer_version_arn(
            self,
            "PowertoolsLayer",
            layer_version_arn=f"arn:aws:lambda:{self.region}:017000801446:layer:AWSLambdaPowertoolsPythonV3-python312-x86_64:7",
        )

        # 3. Fonction Lambda
        fn_log_group = logs.LogGroup(
            self,
            "ChatbotHandlerLogs",
            retention=cfg.cw_retention,
            removal_policy=cfg.removal_policy,
        )
        # Écriture dans son propre log group uniquement (au lieu de la policy gérée AWSLambdaBasicExecutionRole)
        fn_log_group.grant_write(lambda_role)
        chatbot_fn = _lambda.Function(
            self,
            "ChatbotHandler",
            function_name=cfg.resource_name("bedrock-chat-handler"),
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=_lambda.Code.from_asset("lambda"),
            role=lambda_role,
            timeout=Duration.seconds(30),
            reserved_concurrent_executions=cfg.reserved_concurrency,
            tracing=_lambda.Tracing.ACTIVE,
            log_group=fn_log_group,
            environment={
                "POWERTOOLS_SERVICE_NAME": cfg.resource_name("bedrock-chat"),
                "POWERTOOLS_LOG_LEVEL": cfg.log_level,
                "PROMPT_ARN": prompt_version.attr_arn,
                "HISTORY_TABLE": history_table.table_name,
                "HISTORY_TTL_SECONDS": str(cfg.session_ttl_hours * 3600),
                "HISTORY_MAX_MESSAGES": str(cfg.history_max_messages),
                "GUARDRAIL_ARN": guardrail.attr_guardrail_arn,
                "GUARDRAIL_ID": guardrail.attr_guardrail_id,
                "GUARDRAIL_VERSION": guardrail_version.attr_version,
            },
            layers=[powertools_layer],
        )

        # 4. API Gateway (HTTP API) avec Throttling anti-abus
        http_api = apigwv2.HttpApi(
            self,
            "ChatbotHttpApi",
            api_name=cfg.resource_name("bedrock-chatbot-api"),
        )

        http_api.add_routes(
            path="/chat",
            methods=[apigwv2.HttpMethod.POST],
            integration=integrations.HttpLambdaIntegration("LambdaIntegration", chatbot_fn),
            # Jeton Cognito (en-tête Authorization: Bearer ...) vérifié par API Gateway avant d'invoquer la Lambda :
            # une requête sans jeton valide reçoit un 401 et ne coûte ni Lambda ni Bedrock.
            authorizer=authorizers.HttpJwtAuthorizer(
                "CognitoJwtAuthorizer",
                jwt_issuer,
                jwt_audience=[jwt_audience],
            ),
        )

        # Limite de débit sur le stage $default (2 req/sec, burst 5)
        cfn_stage = http_api.default_stage.node.default_child
        cfn_stage.default_route_settings = apigwv2.CfnStage.RouteSettingsProperty(
            throttling_rate_limit=2,
            throttling_burst_limit=5,
        )

        # Logs d'accès (activés par environnement). L'IP source est une donnée personnelle.
        if cfg.enable_access_logs:
            access_log_group = logs.LogGroup(
                self,
                "HttpApiAccessLogs",
                retention=cfg.cw_retention,
                removal_policy=cfg.removal_policy,
            )
            log_format = json.dumps(
                {
                    "requestId": "$context.requestId",
                    "ip": "$context.identity.sourceIp",
                    "requestTime": "$context.requestTime",
                    "httpMethod": "$context.httpMethod",
                    "routeKey": "$context.routeKey",
                    "status": "$context.status",
                    "responseLength": "$context.responseLength",
                    "integrationLatency": "$context.integrationLatency",
                    "integrationError": "$context.integrationErrorMessage",
                }
            )
            cfn_stage.access_log_settings = apigwv2.CfnStage.AccessLogSettingsProperty(
                destination_arn=access_log_group.log_group_arn,
                format=log_format,
            )

        # 5. Alarmes CloudWatch -> topic SNS -> email
        alarm_topic = sns.Topic(
            self,
            "AlarmTopic",
            topic_name=cfg.resource_name("bedrock-chat-alarms"),
            enforce_ssl=True,
        )
        alarm_topic.add_subscription(subs.EmailSubscription(cfg.alert_email))
        alarm_action = cw_actions.SnsAction(alarm_topic)

        app_dims = {"service": cfg.resource_name("bedrock-chat")}  # dimension posée par Powertools Metrics

        def custom_metric(name: str, period: Duration) -> cloudwatch.Metric:
            return cloudwatch.Metric(
                namespace="BedrockChatApp",
                metric_name=name,
                dimensions_map=app_dims,
                statistic="Sum",
                period=period,
            )

        alarms = {
            # Erreurs serveur côté API (5xx)
            "Api5xx": cloudwatch.Alarm(
                self,
                "Api5xxAlarm",
                alarm_name=cfg.resource_name("api-5xx"),
                alarm_description="Erreurs 5xx sur l'API chatbot",
                metric=http_api.metric_server_error(period=Duration.minutes(5), statistic="Sum"),
                threshold=5,
                evaluation_periods=1,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            ),
            # Latence p95 de l'API (ms). Le timeout Lambda est de 30 s.
            "ApiLatencyP95": cloudwatch.Alarm(
                self,
                "ApiLatencyAlarm",
                alarm_name=cfg.resource_name("api-latency-p95"),
                alarm_description="Latence p95 de l'API supérieure à 10 s",
                metric=http_api.metric_latency(period=Duration.minutes(5), statistic="p95"),
                threshold=10_000,
                evaluation_periods=3,
                datapoints_to_alarm=2,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            ),
            # Exceptions non gérées de la Lambda
            "LambdaErrors": cloudwatch.Alarm(
                self,
                "LambdaErrorsAlarm",
                alarm_name=cfg.resource_name("lambda-errors"),
                alarm_description="Erreurs d'exécution de la Lambda",
                metric=chatbot_fn.metric_errors(period=Duration.minutes(5), statistic="Sum"),
                threshold=1,
                evaluation_periods=1,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            ),
            # Throttling Lambda (concurrence réservée atteinte)
            "LambdaThrottles": cloudwatch.Alarm(
                self,
                "LambdaThrottlesAlarm",
                alarm_name=cfg.resource_name("lambda-throttles"),
                alarm_description="Invocations Lambda rejetées (concurrence réservée atteinte)",
                metric=chatbot_fn.metric_throttles(period=Duration.minutes(5), statistic="Sum"),
                threshold=1,
                evaluation_periods=1,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            ),
            # Throttling Bedrock (métrique émise par le handler)
            "BedrockThrottled": cloudwatch.Alarm(
                self,
                "BedrockThrottledAlarm",
                alarm_name=cfg.resource_name("bedrock-throttled"),
                alarm_description="Appels Bedrock limités (429)",
                metric=custom_metric("BedrockThrottled", Duration.minutes(5)),
                threshold=3,
                evaluation_periods=1,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            ),
            # Consommation de tokens (proxy de coût), seuil défini par environnement
            "TokensPerHour": cloudwatch.Alarm(
                self,
                "TokensPerHourAlarm",
                alarm_name=cfg.resource_name("tokens-per-hour"),
                alarm_description="Consommation de tokens anormalement élevée sur 1 h",
                metric=custom_metric("TotalTokens", Duration.hours(1)),
                threshold=cfg.max_tokens_per_hour,
                evaluation_periods=1,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            ),
        }
        for alarm in alarms.values():
            alarm.add_alarm_action(alarm_action)
        Tags.of(self).add("Stack", "api")

        # --- Acquittements cdk-nag (chacun justifié) ---
        default_policy = lambda_role.node.find_child("DefaultPolicy")
        acknowledge(
            default_policy,
            "AwsSolutions-IAM5[Resource::*]",
            "X-Ray (PutTraceSegments, PutTelemetryRecords) ne supporte pas les permissions au niveau ressource.",
        )
        acknowledge(
            default_policy,
            f"AwsSolutions-IAM5[Resource::<{self.get_logical_id(prompt)}.Arn>:*]",
            "Les versions d'un prompt ont pour ARN '<arn du prompt>:<numéro>' : le joker ne couvre que les versions de ce prompt.",
        )
        acknowledge(
            default_policy,
            f"AwsSolutions-IAM5[Resource::<{self.get_logical_id(fn_log_group.node.default_child)}.Arn>:*]",
            "Les noms de log streams sont générés par Lambda : le joker est limité au log group de la fonction.",
        )
        if cfg.is_inference_profile:
            acknowledge(
                default_policy,
                f"AwsSolutions-IAM5[Resource::arn:aws:bedrock:*::foundation-model/{cfg.bedrock_model_id.split('.', 1)[1]}]",
                "Un profil d'inférence inter-régions route vers plusieurs régions : le modèle de base doit être "
                "autorisé dans chacune. Limité à un seul modèle.",
            )
        acknowledge(
            chatbot_fn,
            "AwsSolutions-L1",
            "Python 3.12 est supporté. Le passage à 3.13 dépend du layer Powertools (ARN python312) : à planifier.",
        )
        if not cfg.enable_access_logs:
            acknowledge(
                http_api.default_stage,
                "AwsSolutions-APIG1",
                "Logs d'accès désactivés dans cet environnement (enable_access_logs=false).",
            )
        if cfg.env_name != "prod":
            acknowledge(
                history_table,
                "AwsSolutions-DDB3",
                "Historique éphémère (TTL de 24 h) : pas de restauration à un instant donné hors production.",
            )
        # URL complète de la route de chat, réutilisée par la stack frontend
        self.chat_url = f"{http_api.api_endpoint}/chat"
        CfnOutput(self, "ApiEndpoint", value=self.chat_url)
