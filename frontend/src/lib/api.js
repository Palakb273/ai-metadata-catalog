import axios from 'axios'
import { getUserId } from './userId'
import { accessToken } from './supabase'

// Local dev: set VITE_API_URL=http://localhost:8000 in frontend/.env.local
const API_BASE = import.meta.env.VITE_API_URL || "https://ai-metadata-catalog.onrender.com"

const api = axios.create({
  baseURL: API_BASE,
  headers: {
    'Content-Type': 'application/json',
  },
})

// Signed in: send the Supabase access token. Guest: send the browser's workspace ID.
api.interceptors.request.use(async (config) => {
  const token = await accessToken()
  if (token) config.headers.Authorization = `Bearer ${token}`
  else config.headers['X-User-Id'] = getUserId()
  return config
})

// Handle error responses
api.interceptors.response.use(
  (response) => response,
  (error) => {
    const message = error.response?.data?.error || error.message || 'An unexpected error occurred'
    return Promise.reject(new Error(message))
  }
)

/**
 * Upload a CSV file for parsing.
 */
export async function uploadCSV(file, schemaName) {
  const formData = new FormData()
  formData.append('file', file)
  if (schemaName) {
    formData.append('schema_name', schemaName)
  }
  const response = await api.post('/upload/csv', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
  return response.data
}

/**
 * Upload a SQL schema for parsing.
 */
export async function uploadSQL(sqlText, schemaName) {
  const response = await api.post('/upload/sql', {
    sql_text: sqlText,
    schema_name: schemaName || null,
  })
  return response.data
}

/**
 * Read a live Postgres schema. The connection string is sent once over HTTPS,
 * used for this request only and never stored by the backend.
 */
export async function connectDatabase(dsn, dbSchema, tables) {
  const engine = /^(mysql|mariadb):\/\//.test(dsn) ? 'mysql' : 'postgres'
  const response = await api.post(`/connect/${engine}`, {
    dsn,
    db_schema: dbSchema || 'public',
    tables: tables && tables.length ? tables : null,
  })
  return response.data
}

/**
 * Ask the SQL agent a question about the connected database.
 */
export async function askDatabase(question, dsn, dbSchema, catalogId, metadata, relationships) {
  const response = await api.post('/agent/sql', {
    question,
    dsn,
    db_schema: dbSchema || 'public',
    catalog_id: catalogId || null,
    metadata,
    relationships,
  })
  return response.data
}

/**
 * Generate AI metadata for parsed columns.
 */
export async function generateMetadata(schemaName, columns, relationships = []) {
  const response = await api.post('/generate-metadata', {
    schema_name: schemaName,
    columns: columns,
    relationships: relationships,
  })
  return response.data
}

/**
 * Send a chat message about the metadata.
 */
export async function sendChatMessage(message, metadata, sessionId, catalogId) {
  const response = await api.post('/chat', {
    message: message,
    metadata: metadata,
    session_id: sessionId || null,
    catalog_id: catalogId || null,
  })
  return response.data
}

/**
 * Fetch the user's analysis history.
 */
export async function fetchHistory() {
  const response = await api.get('/history')
  return response.data
}

export default api

/**
 * Review queue for a saved catalog: columns ordered by how likely they need a human decision.
 */
export async function fetchReviewQueue(catalogId) {
  const response = await api.get(`/catalogs/${encodeURIComponent(catalogId)}/review-queue`)
  return response.data
}

/**
 * Approve a column, or correct its tags/level/description. Returns the updated column.
 */
export async function reviewColumn(catalogId, review) {
  const response = await api.post(`/catalogs/${encodeURIComponent(catalogId)}/review`, review)
  return response.data.column
}

/**
 * DPDP/GDPR exposure report. Saved catalogs are read server-side; unsaved ones send their metadata.
 * format 'md' returns Markdown text for download.
 */
export async function fetchComplianceReport({ catalogId, metadata, schemaName }, format = 'json') {
  const config = format === 'md' ? { params: { format }, responseType: 'text' } : {}
  const response = catalogId
    ? await api.get(`/catalogs/${encodeURIComponent(catalogId)}/compliance`, config)
    : await api.post('/compliance', { metadata, schema_name: schemaName }, config)
  return response.data
}

/**
 * Export a catalog for another tool: 'dbt' (schema.yml text) or 'openmetadata' (JSON).
 */
export async function exportCatalog(format, { catalogId, metadata, schemaName }) {
  const config = format === 'dbt' ? { responseType: 'text' } : {}
  const response = catalogId
    ? await api.get(`/catalogs/${encodeURIComponent(catalogId)}/export/${format}`, config)
    : await api.post(`/export/${format}`, { metadata, schema_name: schemaName }, config)
  return response.data
}

/**
 * Bundled sample catalogs (precomputed, no LLM calls).
 */
export async function fetchSamples() {
  const response = await api.get('/samples')
  return response.data.samples
}

/**
 * Copy a sample into this user's history and return it like a generated catalog.
 */
export async function loadSample(name) {
  const response = await api.post(`/samples/${encodeURIComponent(name)}/load`)
  return response.data
}

/**
 * After sign-in: move this browser's guest catalogs, chats and reviews into the account.
 */
export async function claimGuestWorkspace(guestId) {
  const response = await api.post('/auth/claim', { guest_id: guestId })
  return response.data
}
