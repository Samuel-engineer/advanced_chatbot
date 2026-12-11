#!/usr/bin/env python3
import aws_cdk as cdk

from advanced_chatbot.api_stack import ApiStack
from advanced_chatbot.finops_stack import FinOpsStack
from advanced_chatbot.nag import enable_nag
from config import PROJECT_TAG, load_config

app = cdk.App()
cfg = load_config(app)

env = cdk.Environment(account=cfg.aws_account, region=cfg.aws_region)

FinOpsStack(app, cfg.resource_name("FinOpsStack"), env=env, config=cfg)
ApiStack(app, cfg.resource_name("ApiStack"), env=env, config=cfg)

# Contrôle cdk-nag (AWS Solutions) : une règle violée et non justifiée interrompt la synthèse
enable_nag(app)

# Tags FinOps automatiques sur toutes les ressources déployées
cdk.Tags.of(app).add("Environment", cfg.env_name)
cdk.Tags.of(app).add("Project", PROJECT_TAG)

app.synth()
