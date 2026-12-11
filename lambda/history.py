"""Historique de conversation dans DynamoDB (un élément par message, avec TTL)."""

import os
import time
import uuid

import boto3

TABLE_NAME = os.environ["HISTORY_TABLE"]
TTL_SECONDS = int(os.environ["HISTORY_TTL_SECONDS"])
MAX_MESSAGES = int(os.environ["HISTORY_MAX_MESSAGES"])
MAX_HISTORY_CHARS = 6000  # Plafond du texte d'historique renvoyé au modèle (maîtrise du coût)

dynamodb = boto3.client("dynamodb")


def is_valid_session_id(value) -> bool:
    """Accepte uniquement un UUID v4 sous sa forme canonique (avec tirets)."""
    if not isinstance(value, str):
        return False
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    # Forme canonique stricte (minuscules, avec tirets) : un même UUID ne peut pas désigner deux sessions
    return parsed.version == 4 and str(parsed) == value


def new_session_id() -> str:
    return str(uuid.uuid4())


def _normalize(messages: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Garantit un historique valide pour Converse : commence par 'user', alterne
    user/assistant, finit par 'assistant', et reste sous le plafond de caractères."""
    cleaned: list[tuple[str, str]] = []
    for role, text in messages:
        expected = "user" if not cleaned or cleaned[-1][0] == "assistant" else "assistant"
        if role == expected:
            cleaned.append((role, text))
    if cleaned and cleaned[-1][0] == "user":
        cleaned.pop()
    # Supprime les échanges les plus anciens (par paires) si le texte est trop long
    while cleaned and sum(len(t) for _, t in cleaned) > MAX_HISTORY_CHARS:
        cleaned = cleaned[2:]
    return cleaned


def load_history(session_id: str) -> list[dict]:
    """Retourne les derniers messages non expirés, au format Converse, du plus ancien au plus récent."""
    response = dynamodb.query(
        TableName=TABLE_NAME,
        KeyConditionExpression="session_id = :s",
        # Le TTL DynamoDB peut supprimer avec jusqu'à 48 h de retard : on filtre aussi à la lecture
        FilterExpression="expires_at > :now",
        ExpressionAttributeValues={
            ":s": {"S": session_id},
            ":now": {"N": str(int(time.time()))},
        },
        ScanIndexForward=False,  # du plus récent au plus ancien
        Limit=MAX_MESSAGES,
    )
    ordered = [(i["role"]["S"], i["text"]["S"]) for i in reversed(response.get("Items", []))]
    return [{"role": role, "content": [{"text": text}]} for role, text in _normalize(ordered)]


def save_turn(session_id: str, question: str, answer: str) -> None:
    """Enregistre la question et la réponse de façon atomique (les deux ou aucune)."""
    now_ns = time.time_ns()
    expires_at = str(int(time.time()) + TTL_SECONDS)

    def put(suffix: str, role: str, text: str) -> dict:
        return {
            "Put": {
                "TableName": TABLE_NAME,
                "Item": {
                    "session_id": {"S": session_id},
                    "sk": {"S": f"{now_ns:020d}#{suffix}"},
                    "role": {"S": role},
                    "text": {"S": text},
                    "expires_at": {"N": expires_at},
                },
            }
        }

    dynamodb.transact_write_items(TransactItems=[put("0", "user", question), put("1", "assistant", answer)])
