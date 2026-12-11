#!/usr/bin/env python3
import aws_cdk as cdk

from advanced_chatbot.nag import enable_nag
from advanced_chatbot.stacks import create_stacks
from config import PROJECT_TAG, load_config

app = cdk.App()
cfg = load_config(app)
# -c cd=true : ajoute la stack d'accès GitHub Actions (OIDC), déployée à la main, jamais par le pipeline
create_stacks(app, cfg, include_cd=str(app.node.try_get_context("cd")).lower() == "true")
# Contrôle cdk-nag (AWS Solutions) : une règle violée et non justifiée interrompt la synthèse
enable_nag(app)
# Tags FinOps automatiques sur toutes les ressources déployées
cdk.Tags.of(app).add("Environment", cfg.env_name)
cdk.Tags.of(app).add("Project", PROJECT_TAG)
app.synth()
