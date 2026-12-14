import "next-auth"
import "next-auth/jwt"

declare module "next-auth" {
  interface Session {
    /** Jeton d'accès Cognito, envoyé à l'API par le serveur. Absent si la session n'est plus valide. */
    accessToken?: string
    /** Présent quand le jeton n'a pas pu être renouvelé : l'utilisateur doit se reconnecter. */
    error?: "RefreshTokenError"
  }
}

declare module "next-auth/jwt" {
  interface JWT {
    accessToken?: string
    refreshToken?: string
    /** Expiration du jeton d'accès, en secondes depuis l'epoch. */
    expiresAt?: number
    error?: "RefreshTokenError"
  }
}
