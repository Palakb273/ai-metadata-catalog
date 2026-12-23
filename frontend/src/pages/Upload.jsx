import { useState, useRef, useEffect } from 'react'
import { useNavigate } from 'react-router-dom'
import { uploadCSV, uploadSQL, connectDatabase, generateMetadata, fetchSamples, loadSample } from '../lib/api'
import { rememberConnection } from '../lib/dbSession'
import Spinner from '../components/Spinner'

export default function Upload() {
  const [activeTab, setActiveTab] = useState('csv')
  const [schemaName, setSchemaName] = useState('')
  const [file, setFile] = useState(null)
  const [sqlText, setSqlText] = useState('')
  const [dsn, setDsn] = useState('')
  const [dbSchema, setDbSchema] = useState('public')
  const [dbTables, setDbTables] = useState('')
  const [loading, setLoading] = useState(false)
  const [statusMessage, setStatusMessage] = useState('')
  const [error, setError] = useState(null)
  const [isDragging, setIsDragging] = useState(false)
  const fileInputRef = useRef(null)
  const navigate = useNavigate()

  const handleFileDrop = (e) => {
    e.preventDefault()
    setIsDragging(false)
    const droppedFile = e.dataTransfer.files[0]
    if (droppedFile && droppedFile.name.toLowerCase().endsWith('.csv')) {
      setFile(droppedFile)
      if (!schemaName) setSchemaName(droppedFile.name.replace('.csv', ''))
    } else {
      setError('Please drop a valid CSV file')
    }
  }

  const handleFileSelect = (e) => {
    const selectedFile = e.target.files[0]
    if (selectedFile) {
      setFile(selectedFile)
      if (!schemaName) setSchemaName(selectedFile.name.replace('.csv', ''))
    }
  }

  const handleSubmit = async () => {
    setError(null)

    if (activeTab === 'csv' && !file) {
      setError('Please select a CSV file')
      return
    }
    if (activeTab === 'sql' && !sqlText.trim()) {
      setError('Please paste a SQL schema')
      return
    }
    if (activeTab === 'db' && !/^(postgres(ql)?|mysql|mariadb):\/\//.test(dsn.trim())) {
      setError('Enter a postgresql:// or mysql:// connection string')
      return
    }

    setLoading(true)

    try {
      // Step 1: Parse the input
      setStatusMessage('Parsing schema...')
      let parsed

      if (activeTab === 'csv') {
        parsed = await uploadCSV(file, schemaName)
      } else if (activeTab === 'db') {
        setStatusMessage('Reading live schema (read-only)...')
        const tables = dbTables.split(',').map((t) => t.trim()).filter(Boolean)
        parsed = await connectDatabase(dsn.trim(), dbSchema.trim(), tables)
        // In memory only, for the SQL agent (Postgres only for now).
        if (parsed.source === 'postgres') rememberConnection(dsn.trim(), dbSchema.trim())
        setDsn('')
      } else {
        parsed = await uploadSQL(sqlText, schemaName)
      }

      // Step 2: Generate metadata
      setStatusMessage('Generating AI metadata... This may take a moment.')
      const result = await generateMetadata(
        parsed.schema_name || schemaName || 'Untitled Schema',
        parsed.columns,
        parsed.relationships || []
      )

      // Navigate to catalog with generated data
      navigate('/catalog', {
        state: {
          metadata: result.metadata,
          schemaName: result.schema_name || parsed.schema_name,
          rawSchema: parsed.columns,
          relationships: result.relationships || [],
          catalogId: result.catalog_id,
        },
      })
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
      setStatusMessage('')
    }
  }

  const sqlPlaceholder = `CREATE TABLE customers (
  id SERIAL PRIMARY KEY,
  first_name VARCHAR(100) NOT NULL,
  last_name VARCHAR(100) NOT NULL,
  email VARCHAR(255) UNIQUE,
  phone VARCHAR(20),
  date_of_birth DATE,
  annual_income DECIMAL(12, 2),
  is_active BOOLEAN DEFAULT true,
  created_at TIMESTAMP DEFAULT NOW()
);`

  const [samples, setSamples] = useState([])
  useEffect(() => {
    fetchSamples().then(setSamples).catch(() => setSamples([]))  // optional: hide on error
  }, [])

  const openSample = async (name) => {
    setError(null)
    setLoading(true)
    setStatusMessage('Loading sample catalog...')
    try {
      const result = await loadSample(name)
      navigate('/catalog', {
        state: {
          metadata: result.metadata,
          schemaName: result.schema_name,
          rawSchema: [],
          relationships: result.relationships || [],
          catalogId: result.catalog_id,
        },
      })
    } catch (err) {
      setError(err.message)
      setLoading(false)
      setStatusMessage('')
    }
  }

  return (
    <div className="max-w-3xl mx-auto px-4 sm:px-6 py-8 sm:py-12">
      <div className="animate-fade-in">
        {/* Header */}
        <div className="text-center mb-8">
          <h1 className="text-2xl sm:text-3xl font-bold text-surface-800 mb-2">
            Upload Your Schema
          </h1>
          <p className="text-surface-500 text-sm sm:text-base">
            Upload a CSV file or paste a SQL CREATE TABLE statement to generate your AI-powered metadata catalog.
          </p>
        </div>

        {/* Main Card */}
        <div className="bg-white rounded-2xl border border-surface-200 shadow-sm overflow-hidden">
          {/* Tab Selector */}
          <div className="flex border-b border-surface-200 bg-surface-50">
            <button
              id="tab-csv"
              onClick={() => { setActiveTab('csv'); setError(null) }}
              className={`flex-1 py-3.5 px-4 text-sm font-medium transition-all duration-200 relative ${
                activeTab === 'csv'
                  ? 'text-primary-600 bg-white'
                  : 'text-surface-500 hover:text-surface-700'
              }`}
            >
              <span className="flex items-center justify-center gap-2">
                <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
                </svg>
                Upload CSV
              </span>
              {activeTab === 'csv' && (
                <span className="absolute bottom-0 left-0 right-0 h-0.5 bg-primary-500 rounded-full" />
              )}
            </button>
            <button
              id="tab-sql"
              onClick={() => { setActiveTab('sql'); setError(null) }}
              className={`flex-1 py-3.5 px-4 text-sm font-medium transition-all duration-200 relative ${
                activeTab === 'sql'
                  ? 'text-primary-600 bg-white'
                  : 'text-surface-500 hover:text-surface-700'
              }`}
            >
              <span className="flex items-center justify-center gap-2">
                <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M10 20l4-16m4 4l4 4-4 4M6 16l-4-4 4-4" />
                </svg>
                Paste SQL Schema
              </span>
              {activeTab === 'sql' && (
                <span className="absolute bottom-0 left-0 right-0 h-0.5 bg-primary-500 rounded-full" />
              )}
            </button>
            <button
              id="tab-db"
              onClick={() => { setActiveTab('db'); setError(null) }}
              className={`flex-1 py-3.5 px-4 text-sm font-medium transition-all duration-200 relative ${
                activeTab === 'db'
                  ? 'text-primary-600 bg-white'
                  : 'text-surface-500 hover:text-surface-700'
              }`}
            >
              <span className="flex items-center justify-center gap-2">
                <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M4 7c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zm0 0v10c0 1.7 3.6 3 8 3s8-1.3 8-3V7M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3" />
                </svg>
                Connect database
              </span>
              {activeTab === 'db' && (
                <span className="absolute bottom-0 left-0 right-0 h-0.5 bg-primary-500 rounded-full" />
              )}
            </button>
          </div>

          <div className="p-6">
            {/* Schema Name Input */}
            <div className="mb-5">
              <label htmlFor="schema-name" className="block text-sm font-medium text-surface-700 mb-1.5">
                Schema Name
              </label>
              <input
                id="schema-name"
                type="text"
                value={schemaName}
                onChange={(e) => setSchemaName(e.target.value)}
                placeholder="e.g. Customer Data, Sales Report"
                className="w-full rounded-xl border border-surface-200 px-4 py-2.5 text-sm text-surface-800 placeholder:text-surface-400 focus:outline-none focus:ring-2 focus:ring-primary-500/30 focus:border-primary-400 transition-all duration-200"
              />
            </div>

            {/* CSV Upload Area */}
            {activeTab === 'csv' && (
              <div
                id="csv-drop-zone"
                onDragOver={(e) => { e.preventDefault(); setIsDragging(true) }}
                onDragLeave={() => setIsDragging(false)}
                onDrop={handleFileDrop}
                onClick={() => fileInputRef.current?.click()}
                className={`border-2 border-dashed rounded-xl p-8 text-center cursor-pointer transition-all duration-200 ${
                  isDragging
                    ? 'border-primary-400 bg-primary-50'
                    : file
                      ? 'border-emerald-300 bg-emerald-50/50'
                      : 'border-surface-300 hover:border-primary-300 hover:bg-primary-50/30'
                }`}
              >
                <input
                  ref={fileInputRef}
                  id="file-input"
                  type="file"
                  accept=".csv"
                  onChange={handleFileSelect}
                  className="hidden"
                />

                {file ? (
                  <div className="animate-fade-in">
                    <div className="w-12 h-12 bg-emerald-100 rounded-xl flex items-center justify-center mx-auto mb-3">
                      <svg className="w-6 h-6 text-emerald-600" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                        <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                      </svg>
                    </div>
                    <p className="text-sm font-medium text-emerald-700">{file.name}</p>
                    <p className="text-xs text-surface-400 mt-1">
                      {(file.size / 1024).toFixed(1)} KB — Click to change
                    </p>
                  </div>
                ) : (
                  <div>
                    <div className="w-12 h-12 bg-surface-100 rounded-xl flex items-center justify-center mx-auto mb-3">
                      <svg className="w-6 h-6 text-surface-400" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.5}>
                        <path strokeLinecap="round" strokeLinejoin="round" d="M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5m-13.5-9L12 3m0 0l4.5 4.5M12 3v13.5" />
                      </svg>
                    </div>
                    <p className="text-sm font-medium text-surface-600">
                      Drop your CSV file here or <span className="text-primary-500">browse</span>
                    </p>
                    <p className="text-xs text-surface-400 mt-1">Supports .csv files</p>
                  </div>
                )}
              </div>
            )}

            {/* SQL Editor */}
            {activeTab === 'sql' && (
              <div>
                <textarea
                  id="sql-input"
                  value={sqlText}
                  onChange={(e) => setSqlText(e.target.value)}
                  placeholder={sqlPlaceholder}
                  rows={12}
                  className="w-full rounded-xl border border-surface-200 px-4 py-3 text-sm font-mono text-surface-700 placeholder:text-surface-400 focus:outline-none focus:ring-2 focus:ring-primary-500/30 focus:border-primary-400 transition-all duration-200 bg-surface-50 resize-y"
                />
              </div>
            )}

            {/* Live database */}
            {activeTab === 'db' && (
              <div className="space-y-4">
                <div>
                  <label htmlFor="db-dsn" className="block text-sm font-medium text-surface-700 mb-1.5">Connection string</label>
                  <input id="db-dsn" type="password" autoComplete="off" spellCheck={false} value={dsn}
                    onChange={(e) => setDsn(e.target.value)}
                    placeholder="postgresql://... or mysql://... (read-only user)"
                    className="w-full rounded-xl border border-surface-200 px-4 py-2.5 text-sm text-surface-800 placeholder:text-surface-400 focus:outline-none focus:ring-2 focus:ring-primary-500/30 focus:border-primary-400 transition-all duration-200 font-mono" />
                  <p className="mt-1.5 text-xs text-surface-400">
                    Use a read-only user. Queries run in a read-only transaction, sample at most 200 rows per table,
                    and the connection string is never stored.
                  </p>
                </div>
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label htmlFor="db-schema" className="block text-sm font-medium text-surface-700 mb-1.5">Schema <span className="font-normal text-surface-400">(MySQL: keep public to use the database in the URL)</span></label>
                    <input id="db-schema" type="text" value={dbSchema} onChange={(e) => setDbSchema(e.target.value)}
                      placeholder="public" className="w-full rounded-xl border border-surface-200 px-4 py-2.5 text-sm text-surface-800 placeholder:text-surface-400 focus:outline-none focus:ring-2 focus:ring-primary-500/30 focus:border-primary-400 transition-all duration-200" />
                  </div>
                  <div>
                    <label htmlFor="db-tables" className="block text-sm font-medium text-surface-700 mb-1.5">Tables (optional)</label>
                    <input id="db-tables" type="text" value={dbTables} onChange={(e) => setDbTables(e.target.value)}
                      placeholder="customers, orders" className="w-full rounded-xl border border-surface-200 px-4 py-2.5 text-sm text-surface-800 placeholder:text-surface-400 focus:outline-none focus:ring-2 focus:ring-primary-500/30 focus:border-primary-400 transition-all duration-200" />
                  </div>
                </div>
              </div>
            )}

            {/* Error */}
            {error && (
              <div className="mt-4 p-3 bg-danger-100/60 border border-red-200 rounded-xl text-sm text-danger-500 animate-fade-in" id="upload-error">
                {error}
              </div>
            )}

            {/* Loading */}
            {loading && (
              <div className="mt-6">
                <Spinner message={statusMessage} />
              </div>
            )}

            {/* Submit Button */}
            {!loading && (
              <button
                id="btn-analyze"
                onClick={handleSubmit}
                className="w-full mt-6 py-3 px-4 bg-primary-500 hover:bg-primary-600 text-white font-medium rounded-xl transition-all duration-200 shadow-md shadow-primary-500/25 hover:shadow-lg hover:shadow-primary-500/30 text-sm flex items-center justify-center gap-2"
              >
                <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M9.813 15.904L9 18.75l-.813-2.846a4.5 4.5 0 00-3.09-3.09L2.25 12l2.846-.813a4.5 4.5 0 003.09-3.09L9 5.25l.813 2.846a4.5 4.5 0 003.09 3.09L15.75 12l-2.846.813a4.5 4.5 0 00-3.09 3.09z" />
                </svg>
                Analyze & Generate Metadata
              </button>
            )}
          </div>

          {samples.length > 0 && !loading && (
            <div className="mt-6" id="samples">
              <p className="text-sm font-medium text-surface-700">No data handy? Open a sample catalog</p>
              <p className="text-xs text-surface-400 mt-0.5">
                Synthetic tables, catalogued in advance by the same pipeline, so it opens instantly.
              </p>
              <div className="grid sm:grid-cols-2 gap-3 mt-3">
                {samples.map((s) => (
                  <button key={s.name} id={`sample-${s.name}`} onClick={() => openSample(s.name)}
                    className="text-left p-4 rounded-xl border border-surface-200 bg-white hover:border-primary-300 hover:bg-primary-50/30 transition-all duration-200">
                    <span className="block text-sm font-semibold text-surface-800">{s.title}</span>
                    <span className="block text-xs text-surface-500 mt-1">{s.summary}</span>
                    <span className="block text-xs text-surface-400 mt-2">{s.tables.length} tables · {s.columns} columns</span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
