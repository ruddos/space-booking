export const CLIENT_STATUS = {
  completed: { label: 'Завершена', cls: 'bg-success-light text-success' },
  confirmed: { label: 'Подтверждена', cls: 'bg-success-light text-success' },
  pending: { label: 'Ждёт оплаты', cls: 'bg-warning-light text-warning' },
  cancelled: { label: 'Отменена', cls: 'bg-danger-light text-danger' },
}

export function canCancelBooking(booking, now = Date.now()) {
  return ['pending', 'confirmed'].includes(booking.status) && new Date(booking.start_time).getTime() > now
}

export function canReviewBooking(booking, now = Date.now()) {
  return booking.is_paid === true && !booking.has_review && ['confirmed', 'completed'].includes(booking.status)
    && new Date(booking.end_time).getTime() <= now
}
