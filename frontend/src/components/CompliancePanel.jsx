import { useEffect, useState } from 'react'
import { fetchComplianceReport } from '../lib/api'

const RATING_STYLE = {
  High: 'bg-danger-50 text-danger-600 border-danger-200',
  Medium: 'bg-amber-50 text-amber-700 border-amber-200',
  Low: 'bg-success-50 text-success-700 border-success-200',
}

export default function CompliancePanel({ metadata, catalogId, schemaName }) {
  const [open, setOpen] = useState(false)
  const [report, setReport] = useState(null)
  const [error, setError] = useState(null)

  // Rebuild whenever the catalog changes (a review can move a column in or out of the report).
  useEffect(() => {
    if (!open) return
    let active = true
    fetchComplianceReport({ catalogId, metadata, schemaName })
      .then((r) => active && (setReport(r), setError(null)))
      .catch((e) => active && setError(e.message))
    return () => { active = false }
  }, [open, catalogId, metadata, schemaName])

  const download = async () => {
    try {
      const md = await fetchComplianceReport({ catalogId, metadata, schemaName }, 'md')
      const link = document.createElement('a')
      link.href = URL.createObjectURL(new Blob([md], { type: 'text/markdown' }))
      link.download = `${schemaName || 'catalog'}_privacy_report.md`
      link.click()
      URL.revokeObjectURL(link.href)
    } catch (e) {
      setError(e.message)
    }
  }

  const s = report?.summary
  return (
    <div className="bg-white rounded-2xl border border-surface-200 overflow-hidden" id="compliance">
      <div className="px-5 py-4 border-b border-surface-100 bg-surface-50/60 flex items-center justify-between gap-4">
        <div>
          <h3 className="text-sm font-semibold text-surface-800">Privacy exposure (DPDP / GDPR)</h3>
          <p className="text-xs text-surface-500 mt-0.5">
            Where personal and special-category data sits, what each law says about it, and what to do next.
          </p>
        </div>
        {!open ? (
          <button onClick={() => setOpen(true)}
            className="px-4 py-2 bg-primary-500 hover:bg-primary-600 text-white text-sm rounded-xl shrink-0">
            Build report
          </button>
        ) : report && (
          <button onClick={download}
            className="px-4 py-2 border border-surface-200 hover:bg-surface-50 text-sm rounded-xl shrink-0">
            Download .md
          </button>
        )}
      </div>

      {open && (
        <div className="p-5 space-y-5">
          {error && <p className="text-sm text-danger-500">{error}</p>}
          {!report && !error && <p className="text-sm text-surface-500">Building report...</p>}
          {s && (
            <>
              <div className="flex flex-wrap gap-3 text-sm">
                <span className={`px-3 py-1 rounded-full border font-medium ${RATING_STYLE[s.risk_rating]}`}>
                  {s.risk_rating} risk · {s.risk_score}/100
                </span>
                <span className="px-3 py-1 rounded-full bg-surface-100 text-surface-700">
                  {s.personal_data_columns} of {s.columns_total} columns hold personal data
                </span>
                <span className="px-3 py-1 rounded-full bg-surface-100 text-surface-700">
                  {s.special_category_columns} special-category
                </span>
                {s.unreviewed_high > 0 && (
                  <span className="px-3 py-1 rounded-full bg-amber-50 text-amber-700">
                    {s.unreviewed_high} High {s.unreviewed_high === 1 ? 'column' : 'columns'} not reviewed
                  </span>
                )}
              </div>

              {report.flags.length > 0 && (
                <ul className="space-y-2">
                  {report.flags.map((f, i) => (
                    <li key={i} className="text-sm text-surface-700 border-l-2 border-amber-400 pl-3">{f.message}</li>
                  ))}
                </ul>
              )}

              {report.findings.length === 0 && (
                <p className="text-sm text-surface-500">No personal data found by the rules.</p>
              )}

              {report.findings.map((f) => (
                <div key={f.category} className="border border-surface-100 rounded-xl p-4">
                  <h4 className="text-sm font-semibold text-surface-800">{f.label}</h4>
                  <div className="flex flex-wrap gap-2 mt-2">
                    {f.columns.map((c) => (
                      <span key={c.column} title={c.evidence}
                        className="text-xs font-mono px-2 py-0.5 rounded bg-surface-100 text-surface-700">
                        {c.column} · {c.level}{c.reviewed ? ' ✓' : ''}
                      </span>
                    ))}
                  </div>
                  <p className="text-xs text-surface-600 mt-3"><span className="font-medium">GDPR:</span> {f.gdpr}</p>
                  <p className="text-xs text-surface-600 mt-1"><span className="font-medium">DPDP Act 2023:</span> {f.dpdp}</p>
                  <ul className="mt-2 text-xs text-surface-700 list-disc pl-5">
                    {f.controls.map((c) => <li key={c}>{c}</li>)}
                  </ul>
                </div>
              ))}

              <p className="text-xs text-surface-400 italic">{report.disclaimer}</p>
            </>
          )}
        </div>
      )}
    </div>
  )
}
