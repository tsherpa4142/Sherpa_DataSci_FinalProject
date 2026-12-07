/// <reference types="vite/client" />

/**
 * Build-time configuration this app reads from `import.meta.env`.
 *
 * Declared explicitly so a typo in a variable name is a compile error rather
 * than a silently `undefined` value discovered in the field.
 */
interface ImportMetaEnv {
  /** Shared review-API key, sent as `X-API-Key`. Unset for local development. */
  readonly VITE_REVIEW_API_KEY?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
