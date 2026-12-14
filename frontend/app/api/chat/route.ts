import { auth } from "@/auth"
import { forwardToBackend, getBackendEndpoint } from "@/lib/chat-backend"

/**
 * POST /api/chat
 *
 * Relaie la question vers l'API chatbot déployée, dont l'URL est lue dans la variable serveur CHAT_API_URL
 * (voir lib/chat-backend.ts). Le navigateur n'appelle jamais l'API directement et ne choisit pas l'URL.
 *
 * Réservé aux utilisateurs connectés : le jeton Cognito de la session est envoyé à l'API, qui le vérifie.
 *
 * Corps attendu : { question: string, sessionId?: string }
 * Réponse       : texte de la réponse, avec l'identifiant de session dans l'en-tête X-Session-Id.
 */
export async function POST(req: Request) {
  // Le proxy filtre déjà les requêtes sans session ; on revérifie ici, car le jeton est lu depuis cette session.
  const session = await auth()
  if (!session?.accessToken || session.error) {
    return Response.json({ error: "Authentification requise." }, { status: 401 })
  }
  const body = await req.json().catch(() => null)
  const question = typeof body?.question === "string" ? body.question.trim() : ""

  if (!question) {
    return Response.json({ error: "Aucune question à envoyer." }, { status: 400 })
  }

  let endpoint: URL
  try {
    endpoint = getBackendEndpoint()
  } catch (error) {
    // Erreur de configuration du serveur : le détail reste dans les logs, pas dans la réponse
    console.error("Chat API configuration error:", error)
    return Response.json({ error: "Le chat n'est pas configuré." }, { status: 500 })
  }

  return forwardToBackend(endpoint, question, body.sessionId, req.signal, session.accessToken)
}
