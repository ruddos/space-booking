import { useState } from 'react'
import { api } from '../../utils/api.js'
import { useApiList } from '../../utils/useApiList.js'

const days = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье']

function Week({ items, path }) {
  const [week, setWeek] = useState(() => days.map((_, day) => items.find((i) => i.day_of_week === day) || null))
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const change = (day, value) => {
    setWeek(week.map((v, i) => (i === day ? value : v)))
    setMessage('')
    setError('')
  }
  async function save(e) {
    e.preventDefault()
    setBusy(true)
    setMessage('')
    setError('')
    try {
      await api(path, {
        method: 'PUT',
        body: week
          .filter(Boolean)
          .map(({ day_of_week, open_time, close_time }) => ({
            day_of_week, open_time: `${open_time.slice(0, 5)}:00`, close_time: `${close_time.slice(0, 5)}:00`,
          })),
      })
      setMessage('Расписание сохранено')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <form className="mt-4 space-y-2" onSubmit={save}>
      <fieldset disabled={busy}>
        {days.map((name, i) => (
          <div key={name} className="flex flex-wrap gap-3 py-1">
            <label className="w-36">
              <input
                type="checkbox"
                checked={!!week[i]}
                onChange={(e) =>
                  change(i, e.target.checked ? { day_of_week: i, open_time: '09:00', close_time: '22:00' } : null)
                }
              />{' '}
              {name}
            </label>
            {week[i] &&
              ['open_time', 'close_time'].map((key, j) => (
                <input
                  required
                  type="time"
                  key={key}
                  aria-label={name + (j ? ' закрытие' : ' открытие')}
                  value={week[i][key].slice(0, 5)}
                  onChange={(e) => change(i, { ...week[i], [key]: e.target.value })}
                />
              ))}
          </div>
        ))}
        <button className="mt-2 font-bold text-accent">Сохранить расписание</button>
      </fieldset>
      <p className="text-sm text-muted">Закрытие в 00:00 означает полночь следующего дня.</p>
      {error && <p role="alert" className="rounded-xl bg-danger-light p-3 text-danger">{error}</p>}
      {message && <p role="status" className="text-success">{message}</p>}
    </form>
  )
}
export default function Schedule({ roomId }) {
  const path = '/admin/rooms/' + roomId + '/schedules'
  const { items, loading, error } = useApiList(path)
  if (loading || error) return <p>{error || 'Загрузка расписания…'}</p>
  return <Week items={items} path={path} />
}
