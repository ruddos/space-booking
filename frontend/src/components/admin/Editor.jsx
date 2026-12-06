import { useEffect, useState } from 'react'
import { api } from '../../utils/api.js'
import { fieldValue, formBody } from './entityFields.js'

const control = 'w-full rounded-xl border border-line bg-white px-3 py-2'
const button = 'rounded-xl border border-line px-4 py-2 font-semibold hover:bg-bg disabled:opacity-50'

export default function Editor({ config, row, self, onSave, onClose, busy }) {
  const [data, setData] = useState(() => Object.fromEntries(config.fields.map((f) => [f.key, fieldValue(row, f)])))
  const lookup = config.fields.find(f => f.lookup)?.lookup
  const [studios, setStudios] = useState([])
  const [studioError, setStudioError] = useState('')
  const [studiosLoading, setStudiosLoading] = useState(Boolean(lookup))
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    if (!lookup) return
    let current = true
    setStudiosLoading(true)
    setStudioError('')
    api(lookup)
      .then(items => current && setStudios(items))
      .catch(e => current && setStudioError(e.message))
      .finally(() => current && setStudiosLoading(false))
    return () => { current = false }
  }, [lookup, revision])
  return (
    <form
      className="my-4 rounded-2xl border border-line bg-white p-5"
      onSubmit={(e) => {
        e.preventDefault()
        onSave(formBody(config.fields, data, row))
      }}
    >
      <h2 className="mb-4 text-xl font-bold">{row ? 'Редактирование' : 'Новая запись'}</h2>
      <div className="grid gap-4 sm:grid-cols-2">
        {config.fields.map((f) => {
          const props = {
            'aria-label': f.label,
            className: control,
            value: data[f.key],
            required: f.required || (f.type === 'password' && !row),
            onChange: (e) => setData({ ...data, [f.key]: f.type === 'checkbox' ? e.target.checked : e.target.value }),
          }
          return (
            <label key={f.key} className="grid gap-1 text-sm font-semibold">
              {f.label}
              {f.lookup ? (
                <select {...props} disabled={busy || studiosLoading || !!studioError}>
                  <option value="">Без студии</option>
                  {data[f.key] && !studios.some(studio => studio.id === Number(data[f.key])) && (
                    <option value={data[f.key]}>Студия № {data[f.key]}</option>
                  )}
                  {studios.map(studio => <option key={studio.id} value={studio.id}>{studio.name}</option>)}
                </select>
              ) : f.options ? (
                <select {...props} disabled={self && f.key === 'role'}>
                  {Object.entries(f.options).map(([v, l]) => (
                    <option key={v} value={v}>
                      {l}
                    </option>
                  ))}
                </select>
              ) : f.type === 'textarea' ? (
                <textarea {...props} minLength={f.minLength} />
              ) : f.type === 'checkbox' ? (
                <input type="checkbox" checked={data[f.key]} onChange={props.onChange} className="size-5" />
              ) : (
                <input
                  {...props}
                  type={f.type}
                  min={f.min}
                  max={f.max}
                  minLength={f.minLength}
                  maxLength={f.maxLength}
                  autoComplete={f.type === 'password' ? 'new-password' : undefined}
                />
              )}
            </label>
          )
        })}
      </div>
      {studiosLoading && <p role="status" className="mt-3 text-sm">Загрузка студий…</p>}
      {studioError && <p role="alert" className="mt-3 text-danger">{studioError} <button type="button" className="underline" onClick={() => setRevision(n => n + 1)}>Повторить загрузку студий</button></p>}
      <div className="mt-4 flex gap-2">
        <button disabled={busy || studiosLoading || !!studioError} className={button}>
          Сохранить
        </button>
        <button type="button" disabled={busy} className={button} onClick={onClose}>
          Закрыть
        </button>
      </div>
    </form>
  )
}

