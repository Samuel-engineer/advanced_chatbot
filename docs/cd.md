# Déploiement continu (CD)

`.github/workflows/cd.yml` déploie un environnement en deux étapes :

1. `cdk deploy --all` : infrastructure (FinOps, API, frontend). `cdk-nag` bloque le déploiement si une règle est violée.
2. Build Amplify du frontend sur le commit déployé, avec la `CHAT_API_URL` à jour. Le CD attend son résultat
   et échoue si le build échoue. Le push ne lance plus de build Amplify (`auto_build` désactivé).

Déclenchement :

- **dev** : automatique après une CI réussie sur un push de `master` (pas sur une pull request) ;
- **tous les environnements** : manuel, onglet *Actions* > *CD* > *Run workflow*, depuis `master` uniquement.

GitHub obtient des identifiants AWS temporaires par OIDC : aucune clé d'accès n'est stockée dans GitHub.

## Mise en place (une fois par environnement)

Exemple pour `dev`. Les commandes AWS utilisent ton accès administrateur local, pas le pipeline.

### 1. Prérequis AWS

- Le compte et la région sont bootstrapés pour CDK : `cdk bootstrap aws://<compte>/<région>`.
- Le secret du token GitHub utilisé par Amplify existe (`frontend_github_token_secret` dans `config.py`).

### 2. Créer l'accès de GitHub à AWS

Dans `cdk.json`, l'environnement doit avoir `cd_repository`, écrit exactement comme dans le `sub` du jeton GitHub :
`"owner/repo"` (format classique) ou `"owner@<id>/repo@<id>"` (format immuable, par défaut pour les dépôts récents).
En cas de doute, lance le CD : s'il échoue à la connexion, l'étape « Diagnostic de la connexion OIDC » affiche le `sub` réel.

Un seul environnement par compte AWS doit avoir `cd_create_oidc_provider: true` : AWS refuse un second fournisseur OIDC
GitHub dans le même compte. Une fois la stack déployée, ne passe **jamais** ce réglage de `true` à `false` :
CloudFormation supprimerait le fournisseur, et toutes les connexions échoueraient
(« The web identity token provided could not be validated »).

```bash
cdk deploy --context env=dev --context cd=true dev-CdStack
```

Le rôle créé s'appelle `<env>-github-deploy` : le workflow en déduit l'ARN, rien n'est à recopier. Cette stack n'est jamais déployée par le pipeline : il ne peut pas modifier ses
propres droits. Pour la mettre à jour, relance cette commande.

### 3. Configurer GitHub

Dans *Settings* > *Environments*, crée l'environnement `dev`. Son nom doit être identique à `env_name` : le rôle AWS
n'accepte que les jobs qui déclarent cet environnement. Ajoute-lui ces variables (*Variables*, pas *Secrets* :
aucune n'est confidentielle) :

| Variable | Valeur |
|---|---|
| `AWS_ACCOUNT_ID` | identifiant du compte AWS |
| `AWS_REGION` | région du déploiement |
| `ALERT_EMAIL` | adresse des alertes (budgets, alarmes) |

Recommandé pour `prod` : *Required reviewers* (validation manuelle avant chaque déploiement) et
*Deployment branches* limité à `master`.

## Erreurs de connexion

| Message | Cause |
|---|---|
| `The web identity token provided could not be validated` | Le fournisseur OIDC GitHub n'existe pas dans le compte (stack CD non déployée, ou fournisseur supprimé). |
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | Le jeton est valide mais ne correspond pas au rôle : `sub` différent (voir le diagnostic), ou `AWS_ACCOUNT_ID` faux. |

## Ce que le pipeline peut faire dans AWS

Le rôle `<env>-github-deploy` a deux permissions :

- assumer les rôles créés par `cdk bootstrap` (déploiement, publication des assets, lecture du contexte) ;
- lancer et suivre un build Amplify (`amplify:StartJob`, `amplify:GetJob`).

Le déploiement passe par le rôle d'exécution CloudFormation du bootstrap, qui a par défaut `AdministratorAccess`.
En pratique, le pipeline peut donc créer n'importe quelle ressource décrite dans le code CDK. C'est la raison de
la validation manuelle recommandée pour `prod`. Pour réduire ce périmètre, voir l'option
`--cloudformation-execution-policies` de `cdk bootstrap`.
