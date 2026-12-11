"""Tests du handler : comportements de sécurité et de fiabilité.

- DynamoDB : vraie table simulée par moto (fixture `table`).
- Bedrock Runtime : moto ne gère pas `converse` ni `apply_guardrail`. On utilise un Stubber botocore, qui
  valide chaque appel contre le modèle officiel de l'API (noms et formes des paramètres) et compare les
  paramètres attendus. Un appel non prévu (par exemple un appel au modèle après un blocage) échoue le test.
"""

import json
import uuid
from types import SimpleNamespace

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

import handler
import history
from tests.helpers import stored_messages

SESSION_ID = str(uuid.uuid4())
BLOCKED_TEXT = "BLOQUE"

# Réponses minimales valides pour le modèle de l'API apply_guardrail
_GUARDRAIL_USAGE = {
    "topicPolicyUnits": 0,
    "contentPolicyUnits": 0,
    "wordPolicyUnits": 0,
    "sensitiveInformationPolicyUnits": 0,
    "sensitiveInformationPolicyFreeUnits": 0,
    "contextualGroundingPolicyUnits": 0,
}


def guardrail_pass():
    return {"action": "NONE", "outputs": [], "assessments": [], "usage": _GUARDRAIL_USAGE}


def guardrail_block():
    return {
        "action": "GUARDRAIL_INTERVENED",
        "outputs": [{"text": BLOCKED_TEXT}],
        "assessments": [{"contentPolicy": {"filters": [{"type": "HATE", "confidence": "HIGH", "action": "BLOCKED"}]}}],
        "usage": _GUARDRAIL_USAGE,
    }


def guardrail_anonymize(masked_text):
    return {
        "action": "GUARDRAIL_INTERVENED",
        "outputs": [{"text": masked_text}],
        "assessments": [
            {
                "sensitiveInformationPolicy": {
                    "piiEntities": [{"match": "a@b.c", "type": "EMAIL", "action": "ANONYMIZED"}],
                    "regexes": [],
                }
            }
        ],
        "usage": _GUARDRAIL_USAGE,
    }


def converse_reply(text="réponse du modèle", content=None):
    return {
        "output": {"message": {"role": "assistant", "content": content if content is not None else [{"text": text}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15},
        "metrics": {"latencyMs": 1},
    }


def guardrail_params(source, text):
    return {
        "guardrailIdentifier": "gr-test",
        "guardrailVersion": "1",
        "source": source,
        "content": [{"text": {"text": text}}],
    }


def converse_params(*messages):
    return {"modelId": handler.PROMPT_ARN, "messages": [{"role": r, "content": [{"text": t}]} for r, t in messages]}


@pytest.fixture
def bedrock(table, monkeypatch):
    """Client Bedrock Runtime piloté par un Stubber. Dépend de `table` : moto est actif avant la création."""
    client = boto3.client("bedrock-runtime", region_name="eu-west-1")
    monkeypatch.setattr(handler, "bedrock_runtime", client)
    with Stubber(client) as stub:
        yield stub
        stub.assert_no_pending_responses()  # tout appel prévu a bien eu lieu


def call(body, raw=False):
    context = SimpleNamespace(
        aws_request_id="req-1",
        function_name="test-fn",
        memory_limit_in_mb=128,
        invoked_function_arn="arn:aws:lambda:eu-west-1:123456789012:function:test-fn",
        get_remaining_time_in_millis=lambda: 10_000,
    )
    response = handler.lambda_handler({"body": body if raw else json.dumps(body)}, context)
    return response["statusCode"], json.loads(response["body"])


def expect_model_turn(bedrock, question, answer, *, history_before=()):
    """Prévoit : guardrail d'entrée, appel au modèle, guardrail de sortie (sans intervention)."""
    bedrock.add_response("apply_guardrail", guardrail_pass(), guardrail_params("INPUT", question))
    bedrock.add_response("converse", converse_reply(answer), converse_params(*history_before, ("user", question)))
    bedrock.add_response("apply_guardrail", guardrail_pass(), guardrail_params("OUTPUT", answer))


# --------------------------------------------------------------------------------------------
# Validation des entrées : aucun appel AWS ne doit avoir lieu
# --------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("body", "raw"),
    [
        ("{pas du json", True),
        ("[1, 2]", True),
        ({"question": 42}, False),
        ({"question": "   "}, False),
        ({}, False),
        ({"question": "x" * (handler.MAX_QUESTION_LENGTH + 1)}, False),
        ({"question": "ok", "session_id": "pas-un-uuid"}, False),
        ({"question": "ok", "session_id": uuid.uuid1().hex}, False),  # UUID sans tirets
        ({"question": "ok", "session_id": str(uuid.uuid1())}, False),  # UUID v1
    ],
)
def test_entree_invalide_renvoie_400_sans_appel_aws(bedrock, body, raw):
    status, _ = call(body, raw=raw)
    assert status == 400


# --------------------------------------------------------------------------------------------
# Parcours nominal et historique
# --------------------------------------------------------------------------------------------
def test_premier_message_cree_une_session_et_enregistre_l_echange(bedrock, table):
    expect_model_turn(bedrock, "bonjour", "salut")

    status, body = call({"question": "bonjour"})

    assert status == 200
    assert body["answer"] == "salut"
    assert body["tokens"] == {"input": 10, "output": 5}
    assert history.is_valid_session_id(body["session_id"])
    assert stored_messages(table, body["session_id"]) == [("user", "bonjour"), ("assistant", "salut")]


def test_deux_tours_le_second_recoit_l_historique_dans_l_ordre(bedrock, table):
    expect_model_turn(bedrock, "premiere", "reponse 1")
    assert call({"question": "premiere", "session_id": SESSION_ID})[0] == 200

    expect_model_turn(
        bedrock, "seconde", "reponse 2", history_before=[("user", "premiere"), ("assistant", "reponse 1")]
    )
    status, second = call({"question": "seconde", "session_id": SESSION_ID})

    assert (status, second["session_id"]) == (200, SESSION_ID)
    assert stored_messages(table, SESSION_ID) == [
        ("user", "premiere"),
        ("assistant", "reponse 1"),
        ("user", "seconde"),
        ("assistant", "reponse 2"),
    ]


# --------------------------------------------------------------------------------------------
# Guardrails : ce qui part au client et ce qui est stocké
# --------------------------------------------------------------------------------------------
def test_entree_bloquee_ni_modele_ni_historique(bedrock, table):
    bedrock.add_response("apply_guardrail", guardrail_block(), guardrail_params("INPUT", "contenu interdit"))

    status, body = call({"question": "contenu interdit", "session_id": SESSION_ID})

    assert (status, body["answer"]) == (200, BLOCKED_TEXT)  # aucun appel au modèle n'était prévu
    assert stored_messages(table, SESSION_ID) == []


def test_pii_en_entree_est_masquee_avant_le_modele_et_avant_le_stockage(bedrock, table):
    masked = "écris à {EMAIL}"
    bedrock.add_response("apply_guardrail", guardrail_anonymize(masked), guardrail_params("INPUT", "écris à a@b.c"))
    bedrock.add_response("converse", converse_reply("ok"), converse_params(("user", masked)))
    bedrock.add_response("apply_guardrail", guardrail_pass(), guardrail_params("OUTPUT", "ok"))

    status, _ = call({"question": "écris à a@b.c", "session_id": SESSION_ID})

    assert status == 200
    stored = stored_messages(table, SESSION_ID)
    assert stored[0] == ("user", masked)
    assert "a@b.c" not in json.dumps(stored)


def test_la_reponse_filtree_est_celle_renvoyee_et_stockee(bedrock, table):
    raw_answer, filtered = "contactez jean@example.com", "contactez {EMAIL}"
    bedrock.add_response("apply_guardrail", guardrail_pass(), guardrail_params("INPUT", "contact"))
    bedrock.add_response("converse", converse_reply(raw_answer), converse_params(("user", "contact")))
    bedrock.add_response("apply_guardrail", guardrail_anonymize(filtered), guardrail_params("OUTPUT", raw_answer))

    status, body = call({"question": "contact", "session_id": SESSION_ID})

    assert (status, body["answer"]) == (200, filtered)
    assert "jean@example.com" not in json.dumps(body)
    assert "jean@example.com" not in json.dumps(stored_messages(table, SESSION_ID))


def test_reponse_bloquee_en_sortie_n_est_pas_stockee(bedrock, table):
    bedrock.add_response("apply_guardrail", guardrail_pass(), guardrail_params("INPUT", "q"))
    bedrock.add_response("converse", converse_reply("réponse dangereuse"), converse_params(("user", "q")))
    bedrock.add_response("apply_guardrail", guardrail_block(), guardrail_params("OUTPUT", "réponse dangereuse"))

    status, body = call({"question": "q", "session_id": SESSION_ID})

    assert (status, body["answer"]) == (200, BLOCKED_TEXT)
    assert stored_messages(table, SESSION_ID) == []


# --------------------------------------------------------------------------------------------
# Pannes : dégradation maîtrisée et aucune fuite de détails internes
# --------------------------------------------------------------------------------------------
def _dynamodb_down(*_args, **_kwargs):
    raise ClientError({"Error": {"Code": "InternalServerError", "Message": "x"}}, "DynamoDB")


def test_panne_de_lecture_dynamodb_repond_sans_historique(bedrock, table, monkeypatch):
    monkeypatch.setattr(history, "load_history", _dynamodb_down)
    expect_model_turn(bedrock, "q", "ok")  # le modèle ne reçoit que la question

    status, body = call({"question": "q", "session_id": SESSION_ID})

    assert (status, body["answer"]) == (200, "ok")


def test_panne_d_ecriture_dynamodb_ne_bloque_pas_la_reponse(bedrock, table, monkeypatch):
    monkeypatch.setattr(history, "save_turn", _dynamodb_down)
    expect_model_turn(bedrock, "q", "ok")

    status, body = call({"question": "q", "session_id": SESSION_ID})

    assert (status, body["answer"]) == (200, "ok")


def test_throttling_bedrock_renvoie_429(bedrock, table):
    bedrock.add_response("apply_guardrail", guardrail_pass(), guardrail_params("INPUT", "q"))
    bedrock.add_client_error("converse", service_error_code="ThrottlingException", service_message="détail interne")

    status, body = call({"question": "q", "session_id": SESSION_ID})

    assert status == 429
    assert "détail interne" not in json.dumps(body)


def test_erreur_bedrock_ne_fuit_pas_le_message_aws(bedrock, table):
    bedrock.add_response("apply_guardrail", guardrail_pass(), guardrail_params("INPUT", "q"))
    bedrock.add_client_error(
        "converse",
        service_error_code="AccessDeniedException",
        service_message="User arn:aws:sts::123456789012:assumed-role/secret is not authorized",
    )

    status, body = call({"question": "q", "session_id": SESSION_ID})

    assert status == 502
    assert "123456789012" not in json.dumps(body)
    assert "secret" not in json.dumps(body)


def test_reponse_du_modele_sans_texte_renvoie_502(bedrock, table):
    bedrock.add_response("apply_guardrail", guardrail_pass(), guardrail_params("INPUT", "q"))
    bedrock.add_response("converse", converse_reply(content=[]), converse_params(("user", "q")))

    status, _ = call({"question": "q", "session_id": SESSION_ID})

    assert status == 502
