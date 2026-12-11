/**
 * Relais vers l'API chatbot (AWS) pour la route /api/chat.
 *
 * Contrat de l'API :
 *   POST  { question: string, session_id?: string (UUID v4) }
 *   200   { answer: string, session_id: string, tokens: { input, output } }
 *   4xx / 5xx  { error: string }
 *
 * L'historique de conversation est conservé côté API (clé : session_id). Le frontend n'envoie donc que
 * la dernière question, et mémorise le session_id renvoyé dans l'en-tête X-Session-Id.
 */

export const SESSION_HEADER = "X-Session-Id"

// API Gateway (HTTP API) coupe à 30 s : on abandonne un peu avant pour renvoyer une erreur propre.
const UPSTREAM_TIMEOUT_MS = 28_000
const MAX_ERROR_LENGTH = 300
const SESSION_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/

interface ClientMessage {
  role: string
  content: string
  imageData?: string
}

function jsonError(status: number, message: string): Response {
  return Response.json({ error: message }, { status })
}

/**
 * Retourne l'URL de l'API si CHAT_API_URL est définie, sinon null (mode Vercel AI Gateway).
 * Lève une erreur si la valeur est invalide : https obligatoire, sauf http vers localhost pour le développement.
 */
export function getBackendEndpoint(): URL | null {
  const raw = process.env.CHAT_API_URL?.trim()
  if (!raw) return null

  const url = new URL(raw)
  const isLocal = url.hostname === "localhost" || url.hostname === "127.0.0.1"
  if (url.protocol !== "https:" && !(isLocal && url.protocol === "http:")) {
    throw new Error("CHAT_API_URL doit utiliser https (http n'est accepté que pour localhost).")
  }
  return url
}

export async function forwardToBackend(
  endpoint: URL,
  messages: ClientMessage[],
  sessionId: unknown,
  clientSignal: AbortSignal,
): Promise<Response> {
  const lastUserMessage = [...messages].reverse().find((m) => m.role === "user")
  const question = typeof lastUserMessage?.content === "string" ? lastUserMessage.content.trim() : ""

  if (!question) {
    return jsonError(400, "Aucune question à envoyer.")
  }
  if (lastUserMessage?.imageData) {
    return jsonError(400, "Les images ne sont pas prises en charge par ce chatbot.")
  }

  const payload: { question: string; session_id?: string } = { question }
  if (typeof sessionId === "string" && sessionId) {
    payload.session_id = sessionId // validé par l'API (UUID v4), qui répond 400 sinon
  }

  let upstream: Response
  try {
    upstream = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      cache: "no-store",
      signal: AbortSignal.any([clientSignal, AbortSignal.timeout(UPSTREAM_TIMEOUT_MS)]),
    })
  } catch (error) {
    if (error instanceof Error && error.name === "TimeoutError") {
      return jsonError(504, "Le chatbot met trop de temps à répondre.")
    }
    console.error("Chat backend unreachable:", error)
    return jsonError(502, "Le chatbot est injoignable.")
  }

  const data: unknown = await upstream.json().catch(() => null)
  const body = (typeof data === "object" && data !== null ? data : {}) as Record<string, unknown>

  if (!upstream.ok) {
    // Erreurs client (400, 429...) : statut et message de l'API relayés tels quels.
    if (upstream.status >= 400 && upstream.status < 500) {
      const message =
        typeof body.error === "string" && body.error ? body.error.slice(0, MAX_ERROR_LENGTH) : "Requête refusée par le chatbot."
      return jsonError(upstream.status, message)
    }
    // Erreurs serveur : le détail reste dans les logs du serveur Next.js, le navigateur reçoit un 502 générique.
    console.error("Chat backend error:", upstream.status, body.error)
    return jsonError(502, "Le chatbot a rencontré une erreur.")
  }

  const { answer, session_id: returnedSessionId } = body
  if (typeof answer !== "string" || !answer || typeof returnedSessionId !== "string") {
    return jsonError(502, "Réponse invalide du chatbot.")
  }
  // Valeur placée dans un en-tête HTTP : on n'accepte que la forme UUID attendue
  if (!SESSION_ID_PATTERN.test(returnedSessionId)) {
    return jsonError(502, "Réponse invalide du chatbot.")
  }

  return new Response(answer, {
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store",
      [SESSION_HEADER]: returnedSessionId,
    },
  })
}
