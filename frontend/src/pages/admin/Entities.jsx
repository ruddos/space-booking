import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import PageTitle from '../../components/admin/PageTitle.jsx'
import { entities, fieldValue, formBody } from '../../components/admin/entityFields.js'
import { api } from '../../utils/api.js'
import { useAuth } from '../../utils/auth.jsx'
import { useApiList } from '../../utils/useApiList.js'
import { SORTS, AREA_OPTIONS, FEATURES } from '../../utils/rooms.js'
import Schedule from './Schedule.jsx'

const control = 'w-full rounded-xl border border-line bg-white px-3 py-2'
const button = 'rounded-xl border border-line px-4 py-2 font-semibold hover:bg-bg disabled:opacity-50'

function Editor({ config, row, self, onSave, onClose, busy }) {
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

export default function Entities({ resource }) {
  const config = entities[resource]
  const path = '/admin/' + resource
  const { user, setUser } = useAuth()
  const [filters, setFilters] = useState({})
  const [editing, setEditing] = useState(undefined)
  const [schedule, setSchedule] = useState(null)
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const list = useApiList(path, filters)
  const filter = (key, value) => setFilters({ ...filters, [key]: value })
  async function mutate(method, row, body) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const result = await api(row ? path + '/' + row.id : path, { method, body })
      if (resource === 'users' && row?.id === user.id) setUser(result)
      if (method === 'DELETE')
        setNotice(
          result.status === 'deactivated' ? 'Запись отключена. История бронирований сохранена.' : 'Запись удалена',
        )
      else setNotice('Изменения сохранены')
      setEditing(undefined)
      list.reload()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div>
      <PageTitle title={config.title}>
        <button
          className={button}
          onClick={() => {
            setError('')
            setEditing(null)
          }}
        >
          Создать
        </button>
      </PageTitle>
      <div className="my-4 flex flex-wrap gap-2">
        <input
          className="rounded-xl border border-line p-2"
          aria-label="Поиск"
          placeholder="Поиск"
          value={filters.search || ''}
          onChange={(e) => filter('search', e.target.value)}
        />
        {config.fields
          .filter((f) => ['role', 'category', 'is_active'].includes(f.key))
          .map((f) =>
            f.options || f.key === 'is_active' ? (
              <select
                key={f.key}
                aria-label={f.label}
                className={button}
                onChange={(e) => filter(f.key, e.target.value)}
              >
                <option value="">{f.label} · все</option>
                {Object.entries(f.options || { true: 'Активные', false: 'Неактивные' }).map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </select>
            ) : (
              <input
                key={f.key}
                className={button}
                placeholder={f.label}
                aria-label={f.label}
                onChange={(e) => filter(f.key, e.target.value)}
              />
            ),
          )}
      </div>
      {resource === 'rooms' && (
        <details className="mb-4">
          <summary className="cursor-pointer font-semibold">Фильтры площадок</summary>
          <div className="my-3 flex flex-wrap gap-3">
            {[
              ['min_price', 'Цена от, ₽'],
              ['max_price', 'Цена до, ₽'],
              ['min_area', 'Площадь от, м²'],
              ['max_area', 'Площадь до, м²'],
            ].map(([key, label]) => (
              <label key={key} className="grid gap-1 text-sm">
                {label}
                <input
                  type="number"
                  min="0"
                  className={control}
                  value={filters[key] || ''}
                  onChange={(e) => filter(key, e.target.value)}
                />
              </label>
            ))}
            <label className="grid text-sm">
              Сортировка
              <select
                className={control}
                value={filters.sort || 'rec'}
                onChange={(e) => filter('sort', e.target.value)}
              >
                {SORTS.map((o) => (
                  <option key={o.key} value={o.key}>
                    {o.label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {[
            ['area_range', 'Площадь', AREA_OPTIONS],
            ['features', 'Особенности', FEATURES],
          ].map(([key, label, options]) => (
            <fieldset key={key} className="flex flex-wrap gap-3 py-1">
              <legend className="font-semibold">{label}</legend>
              {options.map((o) => {
                const selected = filters[key] || []
                return (
                  <label key={o.key}>
                    <input
                      type="checkbox"
                      checked={selected.includes(o.key)}
                      onChange={(e) =>
                        filter(key, e.target.checked ? [...selected, o.key] : selected.filter((v) => v !== o.key))
                      }
                    />{' '}
                    {o.label}
                  </label>
                )
              })}
            </fieldset>
          ))}
        </details>
      )}
      {editing !== undefined && (
        <Editor
          key={editing?.id || 'new'}
          config={config}
          row={editing}
          self={resource === 'users' && user.id === editing?.id}
          busy={busy}
          onClose={() => setEditing(undefined)}
          onSave={(body) => mutate(editing ? 'PATCH' : 'POST', editing, body)}
        />
      )}
      {(error || list.error) && (
        <p role="alert" className="my-3 text-danger">
          {error || list.error}
        </p>
      )}
      {notice && (
        <p role="status" className="my-3 text-success">
          {notice}
        </p>
      )}
      {list.loading && <p>Загрузка…</p>}
      {!list.loading && !list.error && !list.items.length && <p>Записей нет</p>}
      <div className="space-y-3">
        {list.items.map((row) => (
          <article key={row.id} className="rounded-2xl border border-line bg-white p-5">
            {row.image_url && (
              <img src={row.image_url} alt="" loading="lazy" className="mb-3 h-28 w-44 rounded-xl object-cover" />
            )}
            <h2 className="text-xl font-bold">{row[config.main]}</h2>
            {resource === 'rooms' && (
              <p className="text-sm text-muted">
                {row.reviews_count ? `★ ${row.rating} · отзывов: ${row.reviews_count}` : 'Пока нет оценок'}
              </p>
            )}
            {resource === 'promo-codes' && (
              <p className="text-sm text-muted">
                Использовано {row.current_uses} из {row.max_uses}
              </p>
            )}
            <dl className="my-3 flex flex-wrap gap-x-5 gap-y-1 text-sm">
              {config.fields
                .filter(
                  (f) => f.key !== config.main && f.key !== 'image_url' && f.type !== 'password' && row[f.key] != null,
                )
                .map((f) => (
                  <div key={f.key}>
                    <dt className="inline text-muted">{f.label} · </dt>
                    <dd className="inline break-words">
                      {f.options?.[row[f.key]] ??
                        (f.type === 'checkbox' ? (row[f.key] ? 'Да' : 'Нет') : fieldValue(row, f))}
                    </dd>
                  </div>
                ))}
            </dl>
            <div className="flex flex-wrap gap-2">
              <button
                className={button}
                disabled={busy}
                onClick={() => {
                  setError('')
                  setEditing(row)
                  window.scrollTo(0, 0)
                }}
              >
                Редактировать
              </button>
              <button
                className={button}
                disabled={busy || (resource === 'users' && user.id === row.id)}
                onClick={() => window.confirm('Удалить «' + row[config.main] + '»?') && mutate('DELETE', row)}
              >
                Удалить
              </button>
              {resource === 'rooms' && (
                <>
                  <button className={button} onClick={() => setSchedule(schedule === row.id ? null : row.id)}>
                    Расписание
                  </button>
                  {row.is_active && (
                    <Link className={button} to={'/rooms/' + row.id}>
                      На сайте →
                    </Link>
                  )}
                </>
              )}
            </div>
            {schedule === row.id && <Schedule roomId={row.id} />}
          </article>
        ))}
      </div>
    </div>
  )
}
