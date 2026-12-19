import { useState } from 'react'
import { askDatabase } from '../lib/api'
import { getConnection, rememberConnection } from '../lib/dbSession'

const STATUS_STYLE = {
  ran: 'text-success-600',
  rejected: 'text-amber-600',
  error: 'text-danger-500',
}

const EXAMPLES = [
  'How many customers are there in each city?',
  'What is the total account balance by account status?',
  'List all customer emails',
]

export default function SqlAgentPanel({ metadata, relationships, catalogId }) {
  const saved = getConnection()
  const [dsn, setDsn] = useState('')
  const [schema, setSchema] = useState(saved?.schema || 'public')
  const [connected, setConnected] = useState(Boolean(saved))
  const [question, setQuestion] = useState('')
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState(null)
  const [error, setError] = useState(null)

  const connect = () => {
    if (!/^postgres(ql)?:\/\//.test(dsn.trim())) {
      setError('Enter a postgresql:// connection string')
      return
    }
    rememberConnection(dsn.trim(), schema.trim())
    setDsn('')
    setConnected(true)
    setError(null)
  }

  const ask = async (q) => {
    const text = (q ?? question).trim()
    const conn = getConnection()
    if (!text || !conn || loading) return
    setQuestion(text)
    setLoading(true)
    setError(null)
    setResult(null)
    try {
      setResult(await askDatabase(text, conn.dsn, conn.schema, catalogId, metadata, relationships))
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="bg-white rounded-2xl border border-surface-200 overflow-hidden" id="sql-agent">
      <div className="px-5 py-4 border-b border-surface-100 bg-surface-50/60">
        <h3 className="text-sm font-semibold text-surface-800">Ask your database</h3>
        <p className="text-xs text-surface-400 mt-0.5">
          The agent writes SQL; a guard checks every query against this catalog's sensitivity tags before it runs
          read-only. High-sensitivity columns can only be counted.
        </p>
      </div>

      <div className="p-5">
        {!connected ? (
          <div className="flex gap-2">
            <input type="password" autoComplete="off" value={dsn} onChange={(e) => setDsn(e.target.value)}
              placeholder="postgresql://readonly_user:password@host:5432/dbname" aria-label="Connection string"
              className="flex-1 rounded-xl border border-surface-200 px-3 py-2 text-sm font-mono" />
            <input type="text" value={schema} onChange={(e) => setSchema(e.target.value)} aria-label="Schema"
              className="w-28 rounded-xl border border-surface-200 px-3 py-2 text-sm" />
            <button onClick={connect} className="px-4 py-2 bg-primary-500 hover:bg-primary-600 text-white text-sm rounded-xl">
              Connect
            </button>
          </div>
        ) : (
          <>
            <div className="flex gap-2">
              <input type="text" value={question} onChange={(e) => setQuestion(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && ask()} placeholder="Ask a question about the data"
                aria-label="Question" className="flex-1 rounded-xl border border-surface-200 px-3 py-2 text-sm" />
              <button onClick={() => ask()} disabled={loading}
                className="px-4 py-2 bg-primary-500 hover:bg-primary-600 disabled:opacity-50 text-white text-sm rounded-xl">
                {loading ? 'Working...' : 'Ask'}
              </button>
            </div>
            {!result && !loading && (
              <div className="flex flex-wrap gap-2 mt-3">
                {EXAMPLES.map((q) => (
                  <button key={q} onClick={() => ask(q)}
                    className="text-xs px-3 py-1.5 rounded-full border border-surface-200 text-surface-500 hover:bg-surface-50">
                    {q}
                  </button>
                ))}
              </div>
            )}
          </>
        )}

        {error && <p className="mt-3 text-sm text-danger-500">{error}</p>}

        {result && (
          <div className="mt-4 space-y-4">
            <p className="text-sm text-surface-800 whitespace-pre-wrap">{result.answer}</p>

            {result.steps.length === 0 && (
              <p className="text-xs text-surface-400">No query was run.</p>
            )}
            {result.steps.length > 0 && <div>
              <p className="text-xs font-medium text-surface-500 mb-2">Agent steps</p>
              <ol className="space-y-2">
                {result.steps.map((s, i) => (
                  <li key={i} className="text-xs border border-surface-100 rounded-lg p-2.5">
                    <span className={`font-medium ${STATUS_STYLE[s.status] || ''}`}>
                      {s.status === 'ran' ? `Ran (${s.row_count} rows)` : s.status === 'rejected' ? 'Rejected by guard' : 'Database error'}
                    </span>
                    <pre className="mt-1 font-mono text-surface-600 whitespace-pre-wrap break-all">{s.sql}</pre>
                    {s.reason && <p className="mt-1 text-surface-400">{s.reason}</p>}
                  </li>
                ))}
              </ol>
            </div>}

            {result.result?.rows?.length > 0 && (
              <div className="overflow-x-auto">
                <table className="text-xs w-full">
                  <thead>
                    <tr>{result.result.columns.map((c) => <th key={c} className="text-left font-medium text-surface-500 pb-1 pr-4">{c}</th>)}</tr>
                  </thead>
                  <tbody>
                    {result.result.rows.slice(0, 20).map((r, i) => (
                      <tr key={i} className="border-t border-surface-100">
                        {r.map((v, j) => <td key={j} className="py-1 pr-4 text-surface-700">{String(v)}</td>)}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
