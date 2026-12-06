import test from 'node:test'
import assert from 'node:assert/strict'
import { paymentLabel } from '../src/utils/payments.js'

test('выбор наличных или счёта не означает оплату', () => {
  assert.equal(paymentLabel(false, 'cash', 'pending'), 'Ожидает оплаты на месте')
  assert.equal(paymentLabel(false, 'invoice', 'pending'), 'Ожидает оплаты по счёту')
  assert.equal(paymentLabel(false, 'card', 'pending'), 'Ожидает оплаты')
  assert.equal(paymentLabel(true, 'cash', 'paid'), 'Оплачено')
  assert.equal(paymentLabel(true, 'card', 'refunded'), 'Оформлен возврат')
})
