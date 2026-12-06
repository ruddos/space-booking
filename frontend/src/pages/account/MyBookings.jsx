import { useEffect, useState } from 'react'
import { useLocation, useOutletContext, Link } from 'react-router-dom'
import { Fragment } from 'react'
import PaymentButton from '../../components/payments/PaymentButton.jsx'
import { paymentLabel, paymentTextClass } from '../../utils/payments.js'
import ReviewForm from '../../components/account/ReviewForm.jsx'
import PageTitle from '../../components/admin/PageTitle.jsx'
import { api } from '../../utils/api.js'
import { CLIENT_STATUS, canCancelBooking, canReviewBooking } from '../../utils/bookings.js'
import { formatPrice, formatSlot } from '../../utils/format.js'
import { categorySingular, routeUrl } from '../../utils/rooms.js'
import { useApiList } from '../../utils/useApiList.js'
import { useFavorites } from '../../utils/useFavorites.js'

const TABS = [
  ['upcoming', 'Предстоящие'],
  ['past', 'Прошедшие'],
  ['cancelled', 'Отменённые'],
]

const btn = 'flex h-11 items-center rounded-xl px-4 text-[14px] font-bold whitespace-nowrap transition-colors disabled:opacity-50'
const dark = `${btn} bg-ink text-white hover:bg-[#2a2a36]`
const light = `${btn} border border-line bg-white hover:bg-bg`
const danger = `${btn} border border-line bg-white text-danger hover:bg-danger-light`

function BookingItem({ b, tab, busy, onCancel, onPay, onReview }) {
  const future = new Date(b.end_time) > new Date()
  const status = CLIENT_STATUS[b.status]
  const room = b.room || {}
  const RoomLink = room.is_active ? Link : 'div'
  const paymentText = paymentLabel(b.is_paid, b.payment?.payment_method, b.payment?.status, b.status)

  return (
    <article className="flex flex-col gap-5 rounded-[22px] border border-line bg-white p-5 sm:flex-row sm:items-center">
      <RoomLink {...(room.is_active ? { to: `/rooms/${room.id}` } : {})} className="shrink-0">
        <img src={room.image_url} alt="" className="h-40 w-full rounded-2xl object-cover sm:h-32 sm:w-44" />
      </RoomLink>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2.5">
          <h3 className="text-[20px] font-extrabold">
            {categorySingular(room.category)} {room.name}
          </h3>
          <span className={`rounded-[14px] px-2.5 py-1 text-[13px] font-bold ${status.cls}`}>{status.label}</span>
        </div>
        <p className={`mt-2 text-sm font-bold ${paymentTextClass(b.is_paid, b.payment?.status, b.status)}`}>{paymentText}</p>
        <p className="mt-2 text-[16px] font-bold">{formatSlot(b.start_time, b.end_time)}</p>
        <p className="mt-1 text-[14px] text-muted">
          {room.address?.replace('Ростов-на-Дону, ', '')} · {formatPrice(b.total_price)} · № {b.booking_number}
        </p>
        {b.cancellation_reason && <p className="text-sm text-muted">Причина отмены: {b.cancellation_reason}</p>}
      </div>
      <div className="flex flex-wrap gap-2">
        {tab === 'past' && canReviewBooking(b) && (
          <button type="button" onClick={() => onReview(b.id)} className={dark}>Оставить отзыв</button>
        )}
        {b.has_review && <span className="self-center text-[14px] font-bold text-success">Отзыв опубликован</span>}
        {tab === 'upcoming' && future && !b.is_paid && ['pending', 'confirmed'].includes(b.status) && (
          <PaymentButton bookingId={b.id} allowOffline onPaid={onPay} />
        )}
        {tab === 'upcoming' && b.status === 'confirmed' && (
          <a href={routeUrl(room.address)} target="_blank" rel="noreferrer" className={dark}>
            Маршрут
          </a>
        )}
        <Link to={`/account/receipt/${b.id}`} className={light}>
          Чек
        </Link>
        {tab === 'upcoming' && canCancelBooking(b) && (
          <button type="button" disabled={busy} onClick={() => onCancel(b)} className={danger}>
            Отменить
          </button>
        )}
        {tab !== 'upcoming' && room.is_active && (
          <Link to={`/rooms/${room.id}`} className={light}>
            Забронировать снова
          </Link>
        )}
      </div>
    </article>
  )
}

export default function MyBookings() {
  const location = useLocation()
  const { refreshUnread } = useOutletContext()
  const [error, setError] = useState('')
  const [tab, setTab] = useState('upcoming')
  const [busyId, setBusyId] = useState(null)
  const [reviewId, setReviewId] = useState(null)
  const [notice, setNotice] = useState(location.state?.notice || '')
  const [favRooms, setFavRooms] = useState([])
  const { favorites } = useFavorites()

  const [search, setSearch] = useState('')
  const [status, setStatus] = useState('')
  const {items: list, loading, error: loadError, reload} = useApiList('/bookings/my', {tab, status, search})

  useEffect(() => {
    api('/favorites').then(setFavRooms).catch(() => setFavRooms([]))
  }, [favorites.length])

  async function cancel(b) {
    setBusyId(b.id)
    setError('')
    try {
      const preview = await api(`/bookings/${b.id}/refund-preview`)
      if (!preview.can_cancel) { setError(preview.reason_if_blocked || preview.description); return }
      const reason = window.prompt(`${preview.description} Возврат: ${formatPrice(preview.refund_amount)}. Укажи причину отмены:`)
      if (reason === null) return
      if (reason.trim().length < 3 || reason.trim().length > 500) {setError('Причина должна содержать от 3 до 500 символов'); return}
      await api(`/bookings/${b.id}/cancel`, { method: 'PATCH', body: {reason: reason.trim()} })
      refreshUnread()
      setNotice('Бронь отменена')
      reload()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div>
      <PageTitle title="Мои бронирования">
        <Link
          to="/catalog"
          className="rounded-xl bg-accent px-5 py-3.5 text-[16px] font-bold text-white transition-colors hover:bg-accent-hover"
        >
          + Новая бронь
        </Link>
      </PageTitle>

      <div className="mt-6 flex flex-wrap gap-2">
        {TABS.map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => { setTab(key); setStatus(''); setReviewId(null) }}
            className={`h-11 rounded-[22px] border px-[19px] text-[15px] font-bold transition-colors ${
              tab === key ? 'border-ink bg-ink text-white' : 'border-line bg-white hover:bg-bg'
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="mt-4 flex flex-wrap gap-2">
        <input aria-label="Поиск брони" placeholder="Номер брони или площадка" value={search} onChange={e => setSearch(e.target.value)} className="rounded-xl border border-line p-2"/>
        <select aria-label="Статус" value={status} onChange={e => setStatus(e.target.value)} className="rounded-xl border border-line p-2"><option value="">Все статусы</option>{Object.entries(CLIENT_STATUS).map(([v,s]) => <option key={v} value={v}>{s.label}</option>)}</select>
      </div>
      {(error || loadError) && <p className="mt-4 rounded-2xl bg-danger-light px-5 py-4 font-semibold text-danger">{error || loadError}</p>}
      {notice && <p role="status" className="mt-4 rounded-2xl bg-success-light p-4 text-success">{notice}</p>}

      <div className="mt-6 space-y-4">
        {loading && <div className="h-[170px] animate-pulse rounded-[22px] border border-line bg-white" />}
        {list.map((b) => (
          <Fragment key={b.id}>
            <BookingItem b={b} tab={tab} busy={busyId === b.id} onCancel={cancel} onPay={reload} onReview={setReviewId} />
            {reviewId === b.id && <ReviewForm booking={b} onClose={() => setReviewId(null)} onSaved={() => {
              reload()
              setReviewId(null)
              setNotice('Спасибо! Отзыв опубликован, оценка площадки обновлена.')
            }} />}
          </Fragment>
        ))}
        {!loading && list.length === 0 && (
          <div className="rounded-[22px] border border-dashed border-line bg-white px-6 py-12 text-center">
            <p className="text-[18px] font-extrabold">
              {tab === 'upcoming' ? 'Предстоящих броней нет' : tab === 'past' ? 'Прошедших броней пока нет' : 'Отменённых броней нет'}
            </p>
            {tab === 'upcoming' && (
              <Link to="/catalog" className="mt-3 inline-block font-bold text-accent hover:underline">
                Найти площадку →
              </Link>
            )}
          </div>
        )}
      </div>

      {favRooms.length > 0 && (
        <section className="mt-10">
          <div className="flex items-center justify-between">
            <h2 className="text-[26px] font-extrabold">Избранное</h2>
            <Link to="/account/favorites" className="text-[16px] font-bold text-accent hover:underline">
              Все →
            </Link>
          </div>
          <div className="mt-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {favRooms.slice(0, 4).map((r) => (
              <Link
                key={r.id}
                to={`/rooms/${r.id}`}
                className="overflow-hidden rounded-[18px] border border-line bg-white transition-shadow hover:shadow-[0_12px_32px_rgba(15,15,20,0.08)]"
              >
                <img src={r.image_url} alt="" className="h-[140px] w-full object-cover" />
                <div className="p-4">
                  <div className="text-[16px] font-extrabold">{r.name}</div>
                  <div className="mt-1 text-[14px] text-muted">
                    {formatPrice(r.price_per_hour)}/час · {r.reviews_count ? `★ ${r.rating}` : 'Нет оценок'}
                  </div>
                </div>
              </Link>
            ))}
          </div>
        </section>
      )}
    </div>
  )
}
