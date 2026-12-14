# Déploiement continu (CD)

Le CD suit le modèle trunk-based : `master` est la seule branche déployée, et un même commit passe par les deux
environnements, `dev` puis `prod`.

```
push sur master -> CI -> déploiement de dev -> approbation manuelle -> déploiement de prod
```

- `.github/workflows/cd.yml` enchaîne les environnements.
- `.github/workflows/deploy.yml` déploie un environnement, pour un commit donné :
  1. vérification que le commit est complet (40 caractères) et appartient à `master` ;
  2. `cdk deploy --all` : infrastructure (FinOps, Auth, API, frontend). `cdk-nag` bloque le déploiement si une règle est violée ;
  3. au premier déploiement seulement, autorisation de l'URL du frontend dans Cognito (voir plus bas) ;
  4. build Amplify du frontend sur le commit déployé, avec la `CHAT_API_URL` à jour. Le CD attend son résultat
     et échoue si le build échoue. Le push ne lance pas de build Amplify (`auto_build` désactivé).

Déclenchement :

- **dev** : automatique après une CI réussie sur un push de `master` (pas sur une pull request) ;
- **prod** : automatique après la réussite de dev, mais le job attend l'approbation d'un relecteur
  (*Required reviewers* de l'environnement GitHub `prod`). Un commit plus récent remplace l'exécution en attente ;
- **manuel** : onglet *Actions* > *CD* > *Run workflow*, depuis `master` uniquement. `dev` relance dev sans nouveau
  commit. `prod` déploie le commit saisi dans `sha` (ou la tête de `master`) : c'est aussi le retour arrière
  vers une version antérieure.

GitHub obtient des identifiants AWS temporaires par OIDC : aucune clé d'accès n'est stockée dans GitHub.

## Connexion des utilisateurs (Cognito)

Cognito n'accepte la redirection de connexion que vers des URLs déclarées (`auth_site_urls`). L'URL Amplify n'existe
qu'après le premier déploiement du frontend, donc :

- **premier déploiement** : le CD déploie tout, lit `FrontendUrl` dans les sorties, puis redéploie seulement
  `<env>-AuthStack` avec cette URL ;
- **déploiements suivants** : le CD lit `FrontendUrl` dans CloudFormation avant `cdk deploy` et la passe par la
  variable `APP_AUTH_SITE_URLS`, donc l'URL n'est jamais remise à sa valeur provisoire.

Ne renseigne pas `auth_site_urls` dans `cdk.json` : cette valeur l'emporterait sur celle du CD.
## Mise en place (une fois par environnement)

Exemple pour `dev` (à répéter pour `prod`). Les commandes AWS utilisent ton accès administrateur local, pas le pipeline.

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

Pour `prod`, ces deux réglages sont nécessaires au flux ci-dessus :

- *Required reviewers* : l'approbation manuelle avant chaque déploiement de prod. Cette protection n'existe que pour
  les dépôts publics, ou privés avec un plan GitHub payant ;
- *Deployment branches* limité à `master`.

Crée aussi la stack CD de prod à la main, une fois (`cdk deploy --context env=prod --context cd=true prod-CdStack`).

## Erreurs de connexion

| Message | Cause |
|---|---|
| `The web identity token provided could not be validated` | Le fournisseur OIDC GitHub n'existe pas dans le compte (stack CD non déployée, ou fournisseur supprimé). |
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | Le jeton est valide mais ne correspond pas au rôle : `sub` différent (voir le diagnostic), ou `AWS_ACCOUNT_ID` faux. |

## Ce que le pipeline peut faire dans AWS

Le rôle `<env>-github-deploy` a trois permissions :

- assumer les rôles créés par `cdk bootstrap` (déploiement, publication des assets, lecture du contexte) ;
- lancer et suivre un build Amplify (`amplify:StartJob`, `amplify:GetJob`) ;
- lire les sorties de la stack frontend de son environnement (`cloudformation:DescribeStacks`).

Le déploiement passe par le rôle d'exécution CloudFormation du bootstrap, qui a par défaut `AdministratorAccess`.
En pratique, le pipeline peut donc créer n'importe quelle ressource décrite dans le code CDK. C'est la raison de
la validation manuelle recommandée pour `prod`. Pour réduire ce périmètre, voir l'option
`--cloudformation-execution-policies` de `cdk bootstrap`.
