"""Tests de la configuration : les garde-fous qui protègent la production."""

import pytest
from pydantic import ValidationError

from config import AppConfig
from tests.helpers import make_config


def test_la_production_refuse_la_suppression_explicite_des_ressources():
    with pytest.raises(ValidationError, match="removal_policy_destroy"):
        make_config("prod", removal_policy_destroy=True)


def test_la_production_ne_peut_pas_heriter_de_la_valeur_par_defaut_destructive():
    """Omettre removal_policy_destroy en prod ne doit jamais appliquer la valeur par défaut (True)."""
    with pytest.raises(ValidationError, match="removal_policy_destroy"):
        AppConfig(
            _env_file=None,
            env_name="prod",
            alert_email="alerts@example.com",
            bedrock_model_id="eu.anthropic.claude-3-5-sonnet-20241022-v2:0",
        )


def test_une_retention_de_logs_inconnue_est_rejetee_au_lieu_d_etre_remplacee():
    with pytest.raises(ValidationError, match="log_retention_days"):
        make_config("dev", log_retention_days=8)


@pytest.mark.parametrize(
    ("model_id", "is_profile"),
    [
        ("eu.anthropic.claude-3-5-sonnet-20241022-v2:0", True),
        ("global.anthropic.claude-haiku-4-5-20251001-v1:0", True),
        ("amazon.nova-lite-v1:0", False),
    ],
)
def test_detection_des_profils_d_inference(model_id, is_profile):
    assert make_config("dev", bedrock_model_id=model_id).is_inference_profile is is_profile
