import { useState } from 'react'
import { reviewColumn } from '../lib/api'

const TYPE_TAGS = ['Numeric', 'Categorical', 'DateTime', 'Boolean', 'Text', 'ID']
const SENS_TAGS = ['PII', 'Financial', 'Health', 'Internal', 'Public']
const LEVELS = ['High', 'Medium', 'Low']

function Select({ id, label, value, options, onChange }) {
  return (
    <label htmlFor={id} className="block text-xs text-surface-500">
      {label}
      <select
        id={id}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="mt-1 w-full rounded-lg border border-surface-200 px-2 py-1.5 text-sm text-surface-700 focus:outline-none focus:ring-2 focus:ring-primary-500/30"
      >
        {options.map((o) => <option key={o} value={o}>{o}</option>)}
      </select>
    </label>
  )
}

/**
 * Approve or correct one column. Corrections are saved to the catalog and
 * become examples the model sees when it classifies similar columns later.
 */
export default function ReviewControls({ column, catalogId, reason, onReviewed }) {
  const [editing, setEditing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(null)
  const [draft, setDraft] = useState({
    data_type_tag: column.data_type_tag,
    sensitivity_tag: column.sensitivity_tag,
    sensitivity_level: column.sensitivity_level,
    description: column.description || '',
  })
  const idBase = `review-${column.column_name.replace(/[^a-zA-Z0-9_-]/g, '_')}`
  const status = column.review?.status

  const submit = async (action) => {
    setSaving(true)
    setError(null)
    try {
      const body = action === 'edit'
        ? { column_name: column.column_name, action, ...draft }
        : { column_name: column.column_name, action }
      onReviewed(await reviewColumn(catalogId, body))
      setEditing(false)
    } catch (err) {
      setError(err.message)
    } finally {
      setSaving(false)
    }
  }

  const set = (field) => (value) => setDraft((d) => ({ ...d, [field]: value }))

  return (
    <div className="mt-3 pt-3 border-t border-surface-100">
      {status ? (
        <p className="text-xs text-emerald-700 mb-2">
          {status === 'edited' ? `Corrected by reviewer (${column.review.changed.join(', ')})` : 'Approved by reviewer'}
        </p>
      ) : reason && (
        <p className="text-xs text-amber-700 mb-2">Review: {reason}</p>
      )}

      {editing ? (
        <div className="space-y-2">
          <div className="grid grid-cols-3 gap-2">
            <Select id={`${idBase}-tag`} label="Sensitivity" value={draft.sensitivity_tag} options={SENS_TAGS} onChange={set('sensitivity_tag')} />
            <Select id={`${idBase}-level`} label="Level" value={draft.sensitivity_level} options={LEVELS} onChange={set('sensitivity_level')} />
            <Select id={`${idBase}-type`} label="Type" value={draft.data_type_tag} options={TYPE_TAGS} onChange={set('data_type_tag')} />
          </div>
          <label htmlFor={`${idBase}-desc`} className="block text-xs text-surface-500">
            Description
            <textarea
              id={`${idBase}-desc`}
              rows={3}
              value={draft.description}
              onChange={(e) => set('description')(e.target.value)}
              className="mt-1 w-full rounded-lg border border-surface-200 px-2 py-1.5 text-sm text-surface-700 focus:outline-none focus:ring-2 focus:ring-primary-500/30"
            />
          </label>
          <div className="flex gap-2">
            <button type="button" disabled={saving} onClick={() => submit('edit')}
              className="text-xs px-3 py-1.5 rounded-lg bg-primary-500 text-white hover:bg-primary-600 disabled:opacity-50">
              {saving ? 'Saving…' : 'Save correction'}
            </button>
            <button type="button" disabled={saving} onClick={() => setEditing(false)}
              className="text-xs px-3 py-1.5 rounded-lg border border-surface-200 text-surface-600 hover:bg-surface-50">
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <div className="flex gap-2">
          {status !== 'approved' && (
            <button type="button" disabled={saving} onClick={() => submit('approve')}
              className="text-xs px-3 py-1.5 rounded-lg border border-emerald-200 text-emerald-700 hover:bg-emerald-50 disabled:opacity-50">
              Approve
            </button>
          )}
          <button type="button" onClick={() => setEditing(true)}
            className="text-xs px-3 py-1.5 rounded-lg border border-surface-200 text-surface-600 hover:bg-surface-50">
            Correct
          </button>
        </div>
      )}
      {error && <p className="text-xs text-danger-500 mt-2">{error}</p>}
    </div>
  )
}
