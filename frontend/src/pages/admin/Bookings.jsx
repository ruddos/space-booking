import { useState } from 'react'
import PageTitle from '../../components/admin/PageTitle.jsx'
import StatusBadge from '../../components/admin/StatusBadge.jsx'
import { SearchIcon } from '../../components/Icons.jsx'
import { useApiList } from '../../utils/useApiList.js'
import { api } from '../../utils/api.js'
import { formatDate, formatPrice, formatSlot } from '../../utils/format.js'

const TABS = [
  { key: 'all', label: 'Все' },
  { key: 'pending', label: 'Ожидают' },
  { key: 'confirmed', label: 'Подтверждены' },
  { key: 'completed', label: 'Завершены' },
  { key: 'cancelled', label: 'Отменены' },
]

function ActionButton({ tone = 'default', ...props }) {
  const tones = {
    primary: 'bg-accent text-white hover:bg-accent-hover border-accent',
    danger: 'bg-white text-danger border-line hover:bg-danger-light',
    default: 'bg-white text-ink border-line hover:bg-bg',
  }
  return (
    <button
      type="button"
      className={`h-9 rounded-[10px] border px-3.5 text-[14px] font-bold whitespace-nowrap transition-colors disabled:opacity-50 ${tones[tone]}`}
      {...props}
    />
  )
}

function History({id}) {
  const {items,loading,error} = useApiList('/admin/bookings/'+id+'/logs')
  if (loading || error) return <p>{error || 'Загрузка…'}</p>
  return <ul>{items.length ? items.map(log => <li className="my-2 text-sm" key={log.id}><StatusBadge status={log.new_status}/> {log.comment} · {formatDate(log.created_at)}</li>) : <li>Записей нет</li>}</ul>
}

export default function Bookings() {
  const [error, setError] = useState('')
  const [tab, setTab] = useState('all')
  const [query, setQuery] = useState('')
  const [busyId, setBusyId] = useState(null)

  const [extra, setExtra] = useState({})
  const [logId, setLogId] = useState(null)
  const {items: visible, loading, error: loadError, reload} = useApiList('/admin/bookings', {status: tab === 'all' ? '' : tab, search: query, ...extra})

  async function changeStatus(booking, status) {
    let reason
    if (status === 'cancelled') {
      reason = window.prompt('Укажи причину отмены брони ' + booking.booking_number)
      if (reason === null) return
      reason = reason.trim()
      if (reason.length < 3 || reason.length > 500) {setError('Причина должна содержать от 3 до 500 символов'); return}
    }
    setBusyId(booking.id)
    setError('')
    try {
      if (status === 'restore') await api(`/admin/bookings/${booking.id}/restore`, {method:'POST'})
      else await api(`/admin/bookings/${booking.id}/status`, {method:'PATCH', body:{status,cancellation_reason:reason}})
      reload()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusyId(null)
    }
  }

  async function confirmPayment(booking) {
    setBusyId(booking.id)
    setError('')
    try {
      await api(`/admin/bookings/${booking.id}/confirm-payment`, { method: 'POST' })
      reload()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div>
      <PageTitle title="Бронирования" text="Все брони площадок и их статусы" />

      <div className="mt-6 flex flex-wrap items-center gap-2">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            onClick={() => setTab(t.key)}
            className={`h-11 rounded-[22px] border px-[18px] text-[15px] font-bold transition-colors ${
              tab === t.key ? 'border-ink bg-ink text-white' : 'border-line bg-white hover:bg-bg'
            }`}
          >
            {t.label}
          </button>
        ))}

        <label className="relative ml-auto w-full sm:w-[280px]">
          <SearchIcon size={18} className="absolute top-1/2 left-3.5 -translate-y-1/2 text-muted" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Номер, клиент, телефон, зал"
            className="h-11 w-full rounded-xl border border-line bg-white pr-4 pl-10 text-[15px] outline-none focus:border-accent"
          />
        </label>
      </div>

      <div className="my-3 flex flex-wrap gap-2">{[['room_id','Номер зала','number'],['user_id','Номер клиента','number'],['date_from','С даты','date'],['date_to','По дату','date']].map(([key,label,type]) => <label key={key} className="grid gap-1 text-sm">{label}<input type={type} min={type === 'number' ? 1 : undefined} value={extra[key] || ''} onChange={e => setExtra({...extra,[key]:e.target.value})} className="w-36 rounded-xl border border-line p-2"/></label>)}</div>
      {(error || loadError) && <p className="mt-4 rounded-2xl bg-danger-light px-5 py-4 font-semibold text-danger">{error || loadError}</p>}

      <div className="mt-4 overflow-x-auto rounded-[22px] border border-line bg-white">
        <table className="w-full min-w-[880px] text-left text-[15px]">
          <thead>
            <tr className="border-b border-line text-[13px] font-bold text-muted">
              <th className="px-5 py-3.5">Бронь</th>
              <th className="px-3 py-3.5">Клиент</th>
              <th className="px-3 py-3.5">Дата и время</th>
              <th className="px-3 py-3.5 text-right">Сумма</th>
              <th className="px-3 py-3.5">Статус</th>
              <th className="px-5 py-3.5" />
            </tr>
          </thead>
          <tbody className="divide-y divide-line-soft">
            {visible.map((b) => (
              <tr key={b.id} className="align-top">
                <td className="px-5 py-4">
                  <div className="flex items-center gap-3">
                    <img src={b.room?.image_url} alt="" className="size-11 shrink-0 rounded-[10px] bg-line-soft object-cover" />
                    <div>
                      <div className="font-bold whitespace-nowrap">{b.room?.name}</div>
                      <div className="text-[13px] whitespace-nowrap text-muted">
                        {b.booking_number || `#${b.id}`} · от {formatDate(b.created_at)}
                      </div>
                    </div>
                  </div>
                </td>
                <td className="px-3 py-4">
                  <div className="font-semibold whitespace-nowrap">{b.contact_name || '—'}</div>
                  <div className="text-[13px] whitespace-nowrap text-muted">{b.contact_phone || 'без телефона'}</div>
                  {(b.additional_services || b.comment) && (
                    <div className="mt-1 max-w-[220px] text-[13px] text-muted">
                      {b.additional_services && <div>+ {b.additional_services}</div>}
                      {b.comment && <div className="italic">«{b.comment}»</div>}
                    </div>
                  )}
                </td>
                <td className="px-3 py-4 whitespace-nowrap">{formatSlot(b.start_time, b.end_time)}</td>
                <td className="px-3 py-4 text-right whitespace-nowrap">
                  <div className="font-extrabold">{formatPrice(b.total_price)}</div>
                  {b.discount_amount > 0 && (
                    <div className="text-[13px] font-semibold text-success">скидка −{formatPrice(b.discount_amount)}</div>
                  )}
                </td>
                <td className="px-3 py-4">
                  <StatusBadge status={b.status} />
                  <p className={`mt-1 text-sm ${b.is_paid ? 'text-success' : 'text-warning'}`}>{b.is_paid ? 'Оплачено' : 'Не оплачено'}</p>
                  {b.cancellation_reason && <p>{b.cancellation_reason}</p>}
                </td>
                <td className="px-5 py-4">
                  <div className="flex flex-col items-stretch gap-2">
                    {!b.is_paid && b.status !== 'cancelled' && (
                      <ActionButton tone="primary" disabled={busyId === b.id} onClick={() => confirmPayment(b)}>
                        Подтвердить оплату
                      </ActionButton>
                    )}
                    {b.status !== 'completed' && new Date(b.end_time) > new Date() && (b.status !== 'cancelled' ? (
                      <ActionButton tone="danger" disabled={busyId === b.id} onClick={() => changeStatus(b, 'cancelled')}>
                        Отменить
                      </ActionButton>
                    ) : (
                      <ActionButton disabled={busyId === b.id} onClick={() => changeStatus(b, 'restore')}>
                        Вернуть
                      </ActionButton>
                    ))}
                    <ActionButton onClick={() => setLogId(logId === b.id ? null : b.id)}>История</ActionButton>
                    {logId === b.id && <History id={b.id}/>}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>

        {loading && <p className="px-5 py-10 text-center text-muted">Загружаем брони…</p>}
        {!loading && visible.length === 0 && (
          <p className="px-5 py-10 text-center text-muted">Ничего не найдено</p>
        )}
      </div>
    </div>
  )
}
