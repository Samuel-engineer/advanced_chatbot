import { NextResponse } from "next/server"
import { auth } from "@/auth"

/**
 * Protège toutes les pages et les routes /api (sauf /api/auth) : sans session valide, une page redirige vers
 * /login et une route API répond 401. Ce fichier est aussi ce qui renouvelle le cookie de session quand le jeton
 * d'accès est expiré (voir auth.ts).
 */
export default auth((req) => {
  const session = req.auth
  if (session && !session.error) {
    return
  }
  if (req.nextUrl.pathname.startsWith("/api/")) {
    return NextResponse.json({ error: "Authentification requise." }, { status: 401 })
  }
  return NextResponse.redirect(new URL("/login", req.url))
})

export const config = {
  // Exclus : routes d'Auth.js, page de connexion, ressources statiques
  matcher: ["/((?!api/auth|login|_next/static|_next/image|favicon\\.ico|.*\\.(?:png|jpg|jpeg|gif|svg|webp|ico)$).*)"],
}
