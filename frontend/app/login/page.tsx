import { redirect } from "next/navigation"
import type { Metadata } from "next"
import { auth, signIn } from "@/auth"
import { Button } from "@/components/ui/button"

export const metadata: Metadata = {
  title: "Connexion - AI Assistant",
}

export default async function LoginPage() {
  const session = await auth()
  if (session && !session.error) {
    redirect("/chat")
  }

  return (
    <main className="flex h-dvh flex-col items-center justify-center gap-6 bg-stone-50 px-6 text-center">
      <div className="space-y-2">
        <h1 className="text-2xl font-semibold text-stone-800">AI Assistant</h1>
        <p className="text-sm text-stone-600">Connectez-vous pour accéder au chat.</p>
      </div>
      <form
        action={async () => {
          "use server"
          await signIn("cognito", { redirectTo: "/chat" })
        }}
      >
        <Button type="submit" size="lg">
          Se connecter
        </Button>
      </form>
    </main>
  )
}
