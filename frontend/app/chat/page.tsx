import { ChatShell } from "@/components/chat/chat-shell"
import { SignOutButton } from "@/components/chat/sign-out-button"
import { cognitoDomain, signOut } from "@/auth"
import type { Metadata } from "next"

export const metadata: Metadata = {
  title: "Chat - AI Assistant",
  description: "Chat with our AI assistant",
}

async function signOutAction() {
  "use server"
  // Fermer seulement la session Auth.js laisserait la session Cognito ouverte : le prochain clic sur
  // « Se connecter » rouvrirait le compte sans mot de passe. On passe donc par la déconnexion de Cognito,
  // qui revient sur ce site (logout_uri, déclaré dans le client Cognito).
  // AUTH_URL est l'adresse publique du site : sur Amplify, l'en-tête Host vaut localhost:3000
  const siteUrl = process.env.AUTH_URL?.trim().replace(/\/$/, "")
  if (!siteUrl) {
    throw new Error("AUTH_URL n'est pas définie.")
  }
  const logoutUrl = new URL(`${cognitoDomain()}/logout`)
  logoutUrl.searchParams.set("client_id", process.env.AUTH_COGNITO_ID ?? "")
  logoutUrl.searchParams.set("logout_uri", siteUrl)
  await signOut({ redirectTo: logoutUrl.toString() })
}

export default function ChatPage() {
  return (
    <>
      <ChatShell />
      <SignOutButton action={signOutAction} />
    </>
  )
}
