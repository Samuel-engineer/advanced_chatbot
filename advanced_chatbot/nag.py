"""cdk-nag : contrôle des bonnes pratiques AWS Solutions à chaque synthèse.

Toute règle violée et non acquittée interrompt `cdk synth` / `cdk deploy`. Un acquittement doit toujours
porter une raison écrite, au plus près de la ressource concernée.
"""

from aws_cdk import Acknowledgment, App, Validations
from cdk_nag import AwsSolutionsChecks
from constructs import IConstruct


def enable_nag(app: App) -> None:
    Validations.of(app).add_plugins(AwsSolutionsChecks(app))


def acknowledge(construct: IConstruct, rule_id: str, reason: str) -> None:
    """Acquitte une règle AWS Solutions (ex: 'AwsSolutions-IAM5[Resource::*]') avec sa justification."""
    Validations.of(construct).acknowledge(Acknowledgment(id=f"AwsSolutions::{rule_id}", reason=reason))
