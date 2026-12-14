import { headers } from "next/headers"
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
  const requestHeaders = await headers()
  const host = requestHeaders.get("x-forwarded-host") ?? requestHeaders.get("host")
  const isLocal = host?.startsWith("localhost") || host?.startsWith("127.0.0.1")
  const protocol = requestHeaders.get("x-forwarded-proto") ?? (isLocal ? "http" : "https")
  const logoutUrl = new URL(`${cognitoDomain()}/logout`)
  logoutUrl.searchParams.set("client_id", process.env.AUTH_COGNITO_ID ?? "")
  logoutUrl.searchParams.set("logout_uri", `${protocol}://${host}`)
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
