import type { ErrorEvent } from "@/lib/csl/protocol";
import type { useI18n } from ".";

type Translate = ReturnType<typeof useI18n>["t"];

/**
 * What the learner reads for a server error, in the page's language. The server's own `message` is English
 * and meant for the logs and the admin page, so only its `code` (WebSocket) or HTTP status is used here.
 */
export function errorText(error: Pick<ErrorEvent, "code">, t: Translate): string {
  switch (error.code) {
    case "timeout":
      return t("errorTimeout");
    case "pipeline_error":
      return t("errorPipeline");
    case "internal_error":
      return t("errorInternal");
    case "invalid_command":
    case "bad_command":
      return t("errorCommand");
    default:
      return t("errorGeneric");
  }
}

/**
 * A failed request to start a session. `status` is the HTTP status, undefined when the server was not reached.
 * A 422 keeps the server's text: the client already refuses an empty topic, so it is a mistyped
 * `?pipeline=` name, and the text lists the ones that exist.
 */
export function startErrorText(status: number | undefined, t: Translate, detail?: string): string {
  switch (status) {
    case undefined:
      return t("errorNetwork");
    case 403:
      return t("startErrorAccessCode");
    case 404:
      return t("startErrorUser");
    case 422:
      return detail || t("startErrorInvalid");
    case 429:
      return t("startErrorTooMany");
    case 503:
      return t("startErrorBusy");
    default:
      return t("errorGeneric");
  }
}
