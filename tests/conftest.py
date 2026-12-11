"""Configuration commune des tests.

Le dossier `lambda/` ne peut pas être importé comme un package (`lambda` est un mot réservé de Python),
on l'ajoute donc au chemin de recherche, comme le fait le runtime Lambda.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lambda"))

# Variables lues à l'import par handler.py et history.py. Elles doivent exister avant tout import.
os.environ.update(
    {
        "AWS_DEFAULT_REGION": "eu-west-1",
        "AWS_ACCESS_KEY_ID": "testing",  # noqa: S105
        "AWS_SECRET_ACCESS_KEY": "testing",  # noqa: S105
        "POWERTOOLS_TRACE_DISABLED": "true",
        "PROMPT_ARN": "arn:aws:bedrock:eu-west-1:123456789012:prompt/ABCDEFGHIJ:1",
        "GUARDRAIL_ID": "gr-test",
        "GUARDRAIL_VERSION": "1",
        "HISTORY_TABLE": "test-chat-history",
        "HISTORY_TTL_SECONDS": "86400",
        "HISTORY_MAX_MESSAGES": "10",
    }
)

import boto3  # noqa: E402  (après la configuration de l'environnement ci-dessus)
import pytest  # noqa: E402
from moto import mock_aws  # noqa: E402


@pytest.fixture
def table(monkeypatch):
    """Vraie table DynamoDB simulée par moto, avec le même schéma que la stack CDK."""
    import history

    with mock_aws():
        client = boto3.client("dynamodb", region_name="eu-west-1")
        client.create_table(
            TableName=os.environ["HISTORY_TABLE"],
            KeySchema=[
                {"AttributeName": "session_id", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "session_id", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setattr(history, "dynamodb", client)
        yield client
