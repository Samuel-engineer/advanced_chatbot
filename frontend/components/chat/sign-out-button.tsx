"use client"

import { LogOut } from "lucide-react"
import { Button } from "@/components/ui/button"
import { SESSION_STORAGE_KEY, STORAGE_KEY } from "./chat-shell"

/**
 * Déconnexion. `action` est une server action (voir app/chat/page.tsx) qui ferme la session Auth.js puis celle de
 * Cognito. La conversation gardée dans le navigateur est effacée : elle ne doit pas être visible du prochain
 * utilisateur de cet appareil.
 */
export function SignOutButton({ action }: { action: () => Promise<void> }) {
  return (
    <form
      action={action}
      onSubmit={() => {
        localStorage.removeItem(STORAGE_KEY)
        localStorage.removeItem(SESSION_STORAGE_KEY)
      }}
      className="absolute top-4 right-4 z-20"
    >
      <Button
        type="submit"
        variant="ghost"
        size="icon"
        className="h-10 w-10 rounded-full bg-zinc-100 hover:bg-zinc-200 text-stone-600"
        aria-label="Se déconnecter"
      >
        <LogOut className="w-5 h-5" />
      </Button>
    </form>
  )
}
