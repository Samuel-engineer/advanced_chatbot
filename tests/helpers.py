"""Aides partagées par les tests."""

import os
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import assertions

from advanced_chatbot.nag import enable_nag
from advanced_chatbot.stacks import create_stacks
from config import PROJECT_TAG, AppConfig

ROOT = Path(__file__).resolve().parent.parent
ACCOUNT, REGION = "123456789012", "eu-west-1"


def stored_messages(client, session_id):
    """Contenu de la table pour une session, dans l'ordre chronologique : [(role, texte), ...]."""
    response = client.query(
        TableName=os.environ["HISTORY_TABLE"],
        KeyConditionExpression="session_id = :s",
        ExpressionAttributeValues={":s": {"S": session_id}},
    )
    return [(item["role"]["S"], item["text"]["S"]) for item in response["Items"]]


def make_config(env_name="dev", **overrides) -> AppConfig:
    """Configuration de test, indépendante du fichier .env local."""
    values = {
        "env_name": env_name,
        "aws_account": ACCOUNT,
        "aws_region": REGION,
        "alert_email": "alerts@example.com",
        "bedrock_model_id": "eu.anthropic.claude-3-5-sonnet-20241022-v2:0",
        "removal_policy_destroy": env_name != "prod",
        "reserved_concurrency": 10,
    }
    values.update(overrides)
    return AppConfig(_env_file=None, **values)


def build_app(*configs: AppConfig, nag: bool = False, include_cd: bool = False):
    """Construit une app CDK avec les stacks de chaque configuration. Retourne (app, {nom: stack})."""
    previous = Path.cwd()
    os.chdir(ROOT)  # Code.from_asset("lambda") est relatif à la racine du projet
    try:
        app = cdk.App()
        stacks = {}
        for cfg in configs:
            for name, stack in create_stacks(app, cfg, include_cd=include_cd).items():
                stacks[f"{cfg.env_name}-{name}"] = stack
        if nag:
            enable_nag(app)
        cdk.Tags.of(app).add("Environment", configs[0].env_name)
        cdk.Tags.of(app).add("Project", PROJECT_TAG)
        return app, stacks
    finally:
        os.chdir(previous)


def template(stack) -> assertions.Template:
    return assertions.Template.from_stack(stack)
