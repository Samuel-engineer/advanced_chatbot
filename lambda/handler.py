import json
import os

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from botocore.exceptions import ClientError

import history

logger = Logger(service="bedrock-chat")
tracer = Tracer(service="bedrock-chat")
metrics = Metrics(namespace="BedrockChatApp", service="bedrock-chat")

bedrock_runtime = boto3.client("bedrock-runtime")

PROMPT_ARN = os.environ["PROMPT_ARN"]
GUARDRAIL_ID = os.environ["GUARDRAIL_ID"]
GUARDRAIL_VERSION = os.environ["GUARDRAIL_VERSION"]
MAX_QUESTION_LENGTH = 1000  # Limite de longueur pour la question de l'utilisateur

THROTTLING_CODES = {"ThrottlingException", "TooManyRequestsException", "ServiceQuotaExceededException"}
GENERIC_UPSTREAM_ERROR = "Le service est temporairement indisponible."


def _response(status: int, payload: dict, request_id: str) -> dict:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "X-Request-Id": request_id},
        "body": json.dumps(payload, ensure_ascii=False),
    }


def _has_block(node) -> bool:
    """Cherche récursivement une action 'BLOCKED' dans les assessments d'un guardrail."""
    if isinstance(node, dict):
        if node.get("action") == "BLOCKED":
            return True
        return any(_has_block(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_block(v) for v in node)
    return False


def _apply_guardrail(source: str, text: str) -> tuple[bool, str]:
    """Retourne (bloqué, texte à utiliser).

    - Pas d'intervention : texte d'origine.
    - Intervention avec BLOCKED : message de blocage configuré.
    - Intervention sans blocage (ANONYMIZE) : texte masqué.
    """
    result = bedrock_runtime.apply_guardrail(
        guardrailIdentifier=GUARDRAIL_ID,
        guardrailVersion=GUARDRAIL_VERSION,
        source=source,
        content=[{"text": {"text": text}}],
    )
    if result.get("action") != "GUARDRAIL_INTERVENED":
        return False, text

    outputs = result.get("outputs") or []
    safe_text = outputs[0].get("text", "") if outputs else ""
    return _has_block(result.get("assessments")), safe_text


def _parse_body(event: dict) -> tuple[str, str | None] | None:
    """Extrait (question, session_id) du body. Retourne None si le body est invalide.

    session_id est renvoyé tel quel (None s'il est absent) : sa validité est vérifiée par l'appelant.
    """
    try:
        body = json.loads(event.get("body") or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(body, dict):
        return None
    question = body.get("question", "")
    if not isinstance(question, str):
        return None
    return question.strip(), body.get("session_id")


@logger.inject_lambda_context(log_event=False)  # Ne pas logger les prompts bruts (données sensibles)
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def lambda_handler(event, context):
    request_id = context.aws_request_id

    try:
        parsed = _parse_body(event)
        if parsed is None:
            return _response(
                400, {"error": "Corps de requête invalide : 'question' doit être une chaîne de texte."}, request_id
            )
        user_query, session_id = parsed
        if session_id is None:
            session_id = history.new_session_id()
        elif not history.is_valid_session_id(session_id):
            return _response(400, {"error": "'session_id' doit être un UUID v4 valide."}, request_id)
        logger.append_keys(session_id=session_id)
        if not user_query:
            return _response(400, {"error": "Le champ 'question' est requis."}, request_id)
        if len(user_query) > MAX_QUESTION_LENGTH:
            return _response(
                400, {"error": f"Question trop longue (max {MAX_QUESTION_LENGTH} caractères)."}, request_id
            )

        logger.info("Appel Bedrock initié", extra={"query_length": len(user_query)})

        # 1. Guardrail d'entrée
        blocked, user_query = _apply_guardrail("INPUT", user_query)
        if blocked:
            metrics.add_metric(name="GuardrailInputBlocked", unit=MetricUnit.Count, value=1)
            logger.warning("Requête bloquée par le guardrail d'entrée")
            return _response(200, {"answer": user_query, "session_id": session_id}, request_id)

        # 2. Historique de la session. En cas de panne DynamoDB, on répond sans historique.
        try:
            past_messages = history.load_history(session_id)
        except Exception:
            logger.exception("Lecture de l'historique impossible, réponse sans historique")
            metrics.add_metric(name="HistoryReadFailed", unit=MetricUnit.Count, value=1)
            past_messages = []

        # 3. Appel du modèle via l'ARN versionné du Prompt Management (prompt de type CHAT :
        #    le message système vient du prompt, l'historique et la question sont ajoutés ici).
        #    user_query est la version éventuellement anonymisée.
        response = bedrock_runtime.converse(
            modelId=PROMPT_ARN,
            messages=past_messages + [{"role": "user", "content": [{"text": user_query}]}],
        )

        content_blocks = response.get("output", {}).get("message", {}).get("content", [])
        answer = next((b["text"] for b in content_blocks if "text" in b), None)
        if not answer:
            logger.error("Réponse du modèle sans bloc texte")
            return _response(502, {"error": GENERIC_UPSTREAM_ERROR}, request_id)

        # 4. Guardrail de sortie : la version filtrée est celle renvoyée au client
        out_blocked, answer = _apply_guardrail("OUTPUT", answer)
        if out_blocked:
            metrics.add_metric(name="GuardrailOutputBlocked", unit=MetricUnit.Count, value=1)
            logger.warning("Réponse bloquée par le guardrail de sortie")
        else:
            # 5. Enregistre l'échange (versions filtrées uniquement, jamais le texte brut).
            #    Les échanges bloqués ne sont pas conservés. Un échec n'empêche pas la réponse.
            try:
                history.save_turn(session_id, user_query, answer)
            except Exception:
                logger.exception("Enregistrement de l'historique impossible")
                metrics.add_metric(name="HistoryWriteFailed", unit=MetricUnit.Count, value=1)

        # 6. Métriques de tokens (EMF)
        usage = response.get("usage", {})
        input_tokens = usage.get("inputTokens", 0)
        output_tokens = usage.get("outputTokens", 0)
        metrics.add_metric(name="InputTokens", unit=MetricUnit.Count, value=input_tokens)
        metrics.add_metric(name="OutputTokens", unit=MetricUnit.Count, value=output_tokens)
        metrics.add_metric(name="TotalTokens", unit=MetricUnit.Count, value=input_tokens + output_tokens)
        logger.info(
            "Réponse Bedrock reçue",
            extra={"input_tokens": input_tokens, "output_tokens": output_tokens},
        )

        return _response(
            200,
            {
                "answer": answer,
                "session_id": session_id,
                "tokens": {"input": input_tokens, "output": output_tokens},
            },
            request_id,
        )

    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "Unknown")
        # Détail complet dans les logs uniquement, jamais renvoyé au client
        logger.exception("Erreur Bedrock", extra={"error_code": code})
        if code in THROTTLING_CODES:
            metrics.add_metric(name="BedrockThrottled", unit=MetricUnit.Count, value=1)
            return _response(429, {"error": "Trop de requêtes, réessayez plus tard."}, request_id)
        return _response(502, {"error": GENERIC_UPSTREAM_ERROR}, request_id)

    except Exception:
        logger.exception("Erreur inattendue")
        return _response(500, {"error": "Erreur interne."}, request_id)
