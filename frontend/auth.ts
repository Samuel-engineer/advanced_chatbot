import NextAuth from "next-auth"
import Cognito from "next-auth/providers/cognito"
import type { JWT } from "next-auth/jwt"

/**
 * Authentification Auth.js avec Cognito (code d'autorisation + PKCE, client public : aucun secret client).
 *
 * Variables serveur (voir .env.example) :
 *   AUTH_SECRET           chiffre le cookie de session
 *   AUTH_COGNITO_ID       identifiant du client Cognito (sortie CDK "ClientId")
 *   AUTH_COGNITO_ISSUER   émetteur du User Pool (sortie CDK "Issuer")
 *   AUTH_COGNITO_DOMAIN   domaine Managed Login (sortie CDK "DomainUrl"), pour le renouvellement et la déconnexion
 *   AUTH_URL              adresse publique du site, sans slash final (https://master.<id>.amplifyapp.com,
 *                         http://localhost:3000 en local). Sur Amplify, l'en-tête Host vaut localhost:3000 :
 *                         sans AUTH_URL, la redirect_uri envoyée à Cognito serait fausse.
 *
 * Les jetons Cognito restent dans le cookie de session, chiffré et httpOnly. Le jeton d'accès est ensuite envoyé
 * à l'API par la route /api/chat (voir lib/chat-backend.ts).
 */

// Renouvelle le jeton d'accès un peu avant son expiration
const REFRESH_MARGIN_SECONDS = 60

export function cognitoDomain(): string {
  const domain = process.env.AUTH_COGNITO_DOMAIN?.trim().replace(/\/$/, "")
  if (!domain) {
    throw new Error("AUTH_COGNITO_DOMAIN n'est pas définie.")
  }
  return domain
}

async function refreshAccessToken(token: JWT): Promise<JWT> {
  try {
    const response = await fetch(`${cognitoDomain()}/oauth2/token`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        grant_type: "refresh_token",
        client_id: process.env.AUTH_COGNITO_ID ?? "",
        refresh_token: token.refreshToken ?? "",
      }),
      cache: "no-store",
    })
    const data = await response.json()
    if (!response.ok || typeof data.access_token !== "string") {
      throw new Error(`Cognito a refusé le renouvellement : ${data?.error ?? response.status}`)
    }
    return {
      ...token,
      accessToken: data.access_token,
      expiresAt: Math.floor(Date.now() / 1000) + Number(data.expires_in),
      // Cognito ne renvoie pas de nouveau refresh token par défaut : on garde l'actuel
      refreshToken: typeof data.refresh_token === "string" ? data.refresh_token : token.refreshToken,
      error: undefined,
    }
  } catch (error) {
    console.error("Token refresh failed:", error)
    return { ...token, error: "RefreshTokenError" }
  }
}

export const { handlers, auth, signIn, signOut } = NextAuth({
  providers: [
    Cognito({
      clientId: process.env.AUTH_COGNITO_ID,
      issuer: process.env.AUTH_COGNITO_ISSUER,
      // Client public : pas de secret, l'échange du code est protégé par PKCE
      client: { token_endpoint_auth_method: "none" },
      checks: ["pkce", "state", "nonce"],
    }),
  ],
  pages: { signIn: "/login" },
  session: { strategy: "jwt" },
  // L'adresse du site vient d'AUTH_URL (voir plus haut), pas des en-têtes de la requête
  trustHost: true,
  callbacks: {
    async jwt({ token, account }) {
      if (account) {
        // Connexion : on conserve uniquement ce dont le serveur a besoin (pas le jeton d'identité, trop volumineux)
        return {
          ...token,
          accessToken: account.access_token,
          refreshToken: account.refresh_token,
          expiresAt: account.expires_at,
          error: undefined,
        }
      }
      if (token.expiresAt && Date.now() / 1000 < token.expiresAt - REFRESH_MARGIN_SECONDS) {
        return token
      }
      if (!token.refreshToken) {
        return { ...token, error: "RefreshTokenError" }
      }
      return refreshAccessToken(token)
    },
    async session({ session, token }) {
      session.accessToken = token.accessToken
      session.error = token.error
      return session
    },
    // Seules les redirections vers ce site ou vers la déconnexion Cognito sont acceptées
    async redirect({ url, baseUrl }) {
      if (url.startsWith("/")) return `${baseUrl}${url}`
      try {
        if (new URL(url).origin === baseUrl) return url
        const domain = process.env.AUTH_COGNITO_DOMAIN?.trim().replace(/\/$/, "")
        if (domain && url.startsWith(`${domain}/logout?`)) return url
      } catch {
        // URL invalide : retour à l'accueil
      }
      return baseUrl
    },
  },
})
