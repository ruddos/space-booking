export const PAYMENT_METHODS = {
  card: 'Банковская карта',
  sbp: 'СБП',
  invoice: 'Счёт',
  cash: 'Наличные',
}

export function paymentLabel(isPaid, method, status) {
  if (status === 'refunded') return 'Оформлен возврат'
  if (isPaid === true) return 'Оплачено'
  if (method === 'cash') return 'Ожидает оплаты на месте'
  if (method === 'invoice') return 'Ожидает оплаты по счёту'
  return 'Ожидает оплаты'
}
