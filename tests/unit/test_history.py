"""Tests de l'historique contre une vraie table DynamoDB simulée (moto)."""

import os
import time
import uuid

import pytest

import history
from tests.helpers import stored_messages


def test_normalize_garantit_une_alternance_valide_pour_converse():
    messages = [
        ("assistant", "orphelin au début"),  # doit commencer par 'user'
        ("user", "u1"),
        ("user", "doublon"),  # deux 'user' d'affilée
        ("assistant", "a1"),
        ("user", "u2 sans réponse"),  # doit finir par 'assistant'
    ]
    assert history._normalize(messages) == [("user", "u1"), ("assistant", "a1")]


def test_normalize_supprime_les_echanges_les_plus_anciens_au_dela_du_plafond(monkeypatch):
    monkeypatch.setattr(history, "MAX_HISTORY_CHARS", 10)
    messages = [("user", "aaaaaa"), ("assistant", "bbbbbb"), ("user", "c"), ("assistant", "d")]
    # Le plus ancien échange est retiré par paire : l'alternance reste valide
    assert history._normalize(messages) == [("user", "c"), ("assistant", "d")]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (str(uuid.uuid4()), True),
        (str(uuid.uuid4()).upper(), False),  # forme canonique en minuscules uniquement
        (uuid.uuid4().hex, False),
        (str(uuid.uuid1()), False),
        ("../../autre-session", False),
        ("", False),
        (None, False),
        (123, False),
    ],
)
def test_validation_du_session_id(value, expected):
    assert history.is_valid_session_id(value) is expected


def test_aller_retour_ecriture_puis_lecture(table):
    sid = history.new_session_id()
    history.save_turn(sid, "q1", "a1")
    history.save_turn(sid, "q2", "a2")

    assert history.load_history(sid) == [
        {"role": "user", "content": [{"text": "q1"}]},
        {"role": "assistant", "content": [{"text": "a1"}]},
        {"role": "user", "content": [{"text": "q2"}]},
        {"role": "assistant", "content": [{"text": "a2"}]},
    ]


def test_les_sessions_sont_isolees(table):
    a, b = history.new_session_id(), history.new_session_id()
    history.save_turn(a, "question de A", "réponse à A")

    assert history.load_history(b) == []
    assert stored_messages(table, a) == [("user", "question de A"), ("assistant", "réponse à A")]


def test_seuls_les_derniers_messages_sont_charges(table):
    sid = history.new_session_id()
    for n in range(8):  # 16 messages enregistrés, HISTORY_MAX_MESSAGES = 10
        history.save_turn(sid, f"q{n}", f"a{n}")

    loaded = [m["content"][0]["text"] for m in history.load_history(sid)]

    assert loaded == ["q3", "a3", "q4", "a4", "q5", "a5", "q6", "a6", "q7", "a7"]


def test_les_messages_expires_sont_ignores_meme_si_dynamodb_ne_les_a_pas_encore_supprimes(table):
    sid = history.new_session_id()
    now = int(time.time())

    def put(sk, role, text, expires_at):
        table.put_item(
            TableName=os.environ["HISTORY_TABLE"],
            Item={
                "session_id": {"S": sid},
                "sk": {"S": sk},
                "role": {"S": role},
                "text": {"S": text},
                "expires_at": {"N": str(expires_at)},
            },
        )

    put("001", "user", "vieille question", now - 10)
    put("002", "assistant", "vieille réponse", now - 10)
    put("003", "user", "question récente", now + 3600)
    put("004", "assistant", "réponse récente", now + 3600)

    assert [m["content"][0]["text"] for m in history.load_history(sid)] == ["question récente", "réponse récente"]


def test_le_ttl_est_pose_sur_chaque_message(table):
    sid = history.new_session_id()
    history.save_turn(sid, "q", "a")

    items = table.query(
        TableName=os.environ["HISTORY_TABLE"],
        KeyConditionExpression="session_id = :s",
        ExpressionAttributeValues={":s": {"S": sid}},
    )["Items"]

    assert len(items) == 2
    for item in items:
        remaining = int(item["expires_at"]["N"]) - int(time.time())
        assert 86_000 < remaining <= 86_400  # HISTORY_TTL_SECONDS = 86400 (conftest)
