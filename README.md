# Advanced Chatbot

Chatbot sur Amazon Bedrock, déployé avec AWS CDK (Python). Un frontend Next.js, hébergé sur AWS Amplify, réservé aux
utilisateurs connectés via Amazon Cognito, appelle une API protégée par un jeton JWT.

## Architecture

```
Navigateur ──> Next.js (Amplify) ──Bearer <jeton Cognito>──> API Gateway (HTTP API, authorizer JWT) ──> Lambda ──> Bedrock
   │                 │                                                                                    │
   └──── connexion ──┴──> Cognito (Managed Login)                                              DynamoDB (historique)
```

- Le navigateur ne parle qu'à Next.js (`/api/chat`). L'URL de l'API reste côté serveur.
- Next.js obtient les jetons Cognito avec Auth.js (code d'autorisation + PKCE, client public sans secret) et les garde
  dans un cookie de session chiffré.
- API Gateway vérifie le jeton (émetteur et client Cognito) avant d'invoquer la Lambda : une requête sans jeton valide
  reçoit un 401 et ne coûte rien en Lambda ni en Bedrock.

### Stacks CDK (`advanced_chatbot/`)

Créées par `stacks.py`, dans l'ordre des dépendances `auth -> api -> frontend`.

| Stack | Contenu |
|---|---|
| `<env>-FinOpsStack` | Budgets AWS (modèles Bedrock, infrastructure), journalisation des appels Bedrock |
| `<env>-AuthStack` | User Pool Cognito, domaine Managed Login, client OAuth du frontend |
| `<env>-ApiStack` | Prompt et guardrail Bedrock, Lambda (`lambda/`), table DynamoDB de l'historique, HTTP API avec authorizer JWT et throttling, alarmes CloudWatch |
| `<env>-FrontendStack` | App et branche Amplify (Next.js SSR, `WEB_COMPUTE`), secret de session Auth.js. Créée seulement si le dépôt GitHub est renseigné |
| `<env>-CdStack` | Rôle OIDC de GitHub Actions. Déployée à la main, jamais par le pipeline (voir [docs/cd.md](docs/cd.md)) |

`cdk-nag` (règles AWS Solutions) s'exécute à chaque synthèse : une règle violée et non justifiée bloque `cdk synth` et
`cdk deploy`. Les justifications sont écrites dans les stacks (`acknowledge(...)`).

### Arborescence

```
app.py                 point d'entrée CDK
config.py              configuration validée (pydantic) : cdk.json + variables APP_*
advanced_chatbot/      stacks CDK
lambda/                code de la Lambda (handler, historique)
frontend/              application Next.js (Auth.js, chat)
tests/unit/            tests pytest (stacks, cdk-nag, CD, Lambda)
.github/workflows/     CI (lint, tests, synthèse) et CD (dev puis prod)
docs/cd.md             mise en place et fonctionnement du déploiement continu
```

## Environnements

Deux environnements, définis dans `cdk.json` (`context.environments`) : `dev` et `prod`. Chaque valeur peut être
surchargée par une variable d'environnement préfixée `APP_` (ex : `APP_ALERT_EMAIL`), sauf si elle est écrite dans
`cdk.json`, qui l'emporte.

Réglages principaux (`config.py`) :

| Réglage | Rôle |
|---|---|
| `alert_email` | adresse des alertes (budgets, alarmes). Obligatoire, à fournir par `APP_ALERT_EMAIL` |
| `aws_account`, `aws_region` | compte et région du déploiement (`APP_AWS_ACCOUNT`, `APP_AWS_REGION`) |
| `bedrock_model_id` | modèle ou profil d'inférence Bedrock |
| `monthly_budget_usd`, `infra_budget_usd` | budgets mensuels |
| `removal_policy_destroy` | suppression des données avec la stack. Interdit en prod |
| `frontend_repo_owner`, `frontend_repo_name`, `frontend_branch` | dépôt et branche déployés par Amplify |
| `auth_self_sign_up` | inscription libre (`true`) ou comptes créés par un administrateur (`false`) |
| `auth_site_urls` | URLs du site autorisées par Cognito. **Fournies par le CD** : ne pas les écrire dans `cdk.json` |
| `cd_repository`, `cd_create_oidc_provider` | accès de GitHub Actions (voir [docs/cd.md](docs/cd.md)) |

## Prérequis

- Python 3.13 et [uv](https://docs.astral.sh/uv/)
- Node.js 22 et pnpm 9 (frontend), AWS CDK (`npx aws-cdk@2`)
- Un compte AWS bootstrapé pour CDK : `cdk bootstrap aws://<compte>/<région>`
- Un secret Secrets Manager `advancedChatbotGithubToken` contenant `{"github-token": "<token GitHub>"}`, utilisé par
  Amplify pour lire le dépôt
- L'accès au modèle Bedrock choisi, activé dans la région

## Développement de l'infrastructure

```bash
uv sync                                   # dépendances (dont celles de développement)
uv run ruff check . && uv run ruff format --check .
uv run pytest -q                          # tests, cdk-nag inclus
npx aws-cdk@2 synth --context env=dev --quiet
npx aws-cdk@2 diff --context env=dev
```

`--context env=dev|prod` choisit l'environnement (dev par défaut). Fournir au moins `APP_ALERT_EMAIL`, `APP_AWS_ACCOUNT`
et `APP_AWS_REGION` (variables d'environnement ou fichier `.env` à la racine, non versionné).

## Déploiement

Le déploiement normal passe par le CD (trunk-based) :

```
push sur master -> CI -> déploiement de dev -> approbation manuelle -> déploiement de prod
```

Le même commit est déployé en dev puis en prod. Mise en place, déclenchement manuel, retour arrière et erreurs
fréquentes : [docs/cd.md](docs/cd.md).

Au premier déploiement d'un environnement, l'URL Amplify n'existe pas encore : le CD déploie tout, puis redéploie
`<env>-AuthStack` avec cette URL pour l'autoriser dans Cognito. Les fois suivantes, il la lit avant le déploiement.

Déploiement manuel (dépannage seulement) : `cdk deploy --all` n'autorise pas l'URL du site dans Cognito. Il faut la
passer soi-même :

```powershell
$env:APP_AUTH_SITE_URLS = '["https://master.<id-app>.amplifyapp.com"]'
npx aws-cdk@2 deploy --all --context env=dev
```

## Frontend en local

Le frontend local utilise le Cognito et l'API de `dev` déployés : `dev-AuthStack` et `dev-ApiStack` doivent exister.
`http://localhost:3000` est autorisé par le client Cognito hors prod.

1. Copier `frontend/.env.example` en `frontend/.env.local` et le remplir :

   | Variable | Valeur |
   |---|---|
   | `CHAT_API_URL` | sortie `ApiEndpoint` de `dev-ApiStack` |
   | `AUTH_COGNITO_ID` | sortie `ClientId` de `dev-AuthStack` |
   | `AUTH_COGNITO_ISSUER` | sortie `Issuer` de `dev-AuthStack` |
   | `AUTH_COGNITO_DOMAIN` | sortie `DomainUrl` de `dev-AuthStack` |
   | `AUTH_SECRET` | généré par `npx auth secret` |
   | `AUTH_URL` | `http://localhost:3000` (obligatoire en local) |

2. Lancer le serveur :

   ```bash
   cd frontend
   pnpm install
   pnpm dev
   ```

3. Ouvrir exactement `http://localhost:3000` (pas `127.0.0.1`, pas un autre port : Cognito refuserait la redirection).

## Authentification

- **Connexion et inscription** : page Managed Login de Cognito. Mot de passe de 12 caractères minimum, email vérifié
  par code, MFA TOTP optionnel.
- **Parcours** : `/chat` sans session -> `/login` -> Cognito -> `/api/auth/callback/cognito` -> `/chat`.
- **Protection** : `frontend/proxy.ts` redirige les pages vers `/login` et répond 401 sur `/api/*` sans session.
  `/api/chat` revérifie la session et envoie le jeton d'accès à l'API, qui le vérifie à son tour.
- **Session** : jeton d'accès d'une heure, renouvelé automatiquement avec le refresh token (30 jours).
- **Déconnexion** : ferme la session Auth.js puis celle de Cognito, et efface la conversation gardée dans le navigateur.
- **Adresse du site** : `AUTH_URL`. Sur Amplify, elle est définie par la stack frontend, car le serveur Next.js y voit
  `Host: localhost:3000`.

## Dépannage

| Symptôme | Cause probable |
|---|---|
| `.../api/auth/error?error=Configuration` | `AUTH_URL` absente ou fausse : la `redirect_uri` de l'échange du code diffère de celle de la connexion. Le détail est dans les logs du serveur Next.js (`[auth][error]`) |
| `redirect_mismatch` sur la page Cognito | URL du site non autorisée dans le client Cognito (`auth_site_urls`), ou port / hôte local différent de `localhost:3000` |
| `User pool domain ... does not exist in this account` | préfixe de domaine Cognito déjà pris par un autre compte AWS : il est unique par région, tous comptes confondus |
| 401 sur `/api/chat` | session expirée ou absente : se reconnecter |
| Pile CloudFormation en `ROLLBACK_COMPLETE` | échec de la première création : supprimer la pile, puis redéployer |
