/// <reference types="vite/client" />
interface ImportMetaEnv {
  /** Optional absolute API origin; empty = same origin (nginx / vite proxy). */
  readonly VITE_API_BASE?: string
}
