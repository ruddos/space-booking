import { useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import { api } from '../../utils/api.js'
import { PAYMENT_METHODS } from '../../utils/payments.js'

export default function PaymentButton({ bookingId, onPaid, allowOffline = false }) {
  const { refreshUnread } = useOutletContext() || {}
  const [open, setOpen] = useState(false)
  const [method, setMethod] = useState('card')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function pay(e) {
    e.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await api(`/bookings/${bookingId}/pay`, { method: 'POST', params: { payment_method: method } })
      refreshUnread?.()
      onPaid?.()
      setOpen(false)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const button = 'rounded-xl bg-ink px-4 py-3 text-sm font-bold text-white disabled:opacity-50'
  if (!open) return <button type="button" className={button} onClick={() => setOpen(true)}>Оплатить онлайн</button>
  return (
    <form onSubmit={pay} className="space-y-2 rounded-xl border border-line bg-white p-3">
      <label className="grid gap-1 text-sm font-bold">
        Способ оплаты
        <select value={method} onChange={e => setMethod(e.target.value)} disabled={busy} className="rounded-lg border border-line p-2">
          {Object.entries(PAYMENT_METHODS).filter(([key]) => allowOffline || ['card', 'sbp'].includes(key)).map(([key, label]) => (
            <option key={key} value={key}>{label}</option>
          ))}
        </select>
      </label>
      {error && <p role="alert" className="text-sm text-danger">{error}</p>}
      <div className="flex gap-2">
        <button disabled={busy} className={button}>{busy ? 'Обрабатываем…' : ['cash', 'invoice'].includes(method) ? 'Выбрать способ' : 'Оплатить'}</button>
        <button type="button" disabled={busy} onClick={() => setOpen(false)} className="px-3 text-sm font-bold">Закрыть</button>
      </div>
    </form>
  )
}
