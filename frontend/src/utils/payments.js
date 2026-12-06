export const PAYMENT_METHODS = {
  card: 'Банковская карта',
  sbp: 'СБП',
  invoice: 'Счёт',
  cash: 'Наличные',
}

export function paymentLabel(isPaid, method, status, bookingStatus) {
  if (status === 'refunded') return 'Оформлен возврат'
  if (isPaid === true) return 'Оплачено'
  if (status === 'failed' || bookingStatus === 'cancelled') return 'Не оплачено'
  if (method === 'cash') return 'Ожидает оплаты на месте'
  if (method === 'invoice') return 'Ожидает оплаты по счёту'
  return 'Ожидает оплаты'
}

export function paymentTextClass(isPaid, status, bookingStatus) {
  if (status === 'refunded') return 'text-muted'
  if (isPaid === true) return 'text-success'
  if (status === 'failed' || bookingStatus === 'cancelled') return 'text-muted'
  return 'text-warning'
}
