import test from 'node:test'
import assert from 'node:assert/strict'
import { paymentLabel, paymentTextClass } from '../src/utils/payments.js'

test('выбор наличных или счёта не означает оплату', () => {
  assert.equal(paymentLabel(false, 'cash', 'pending'), 'Ожидает оплаты на месте')
  assert.equal(paymentLabel(false, 'invoice', 'pending'), 'Ожидает оплаты по счёту')
  assert.equal(paymentLabel(false, 'card', 'pending'), 'Ожидает оплаты')
  assert.equal(paymentLabel(true, 'cash', 'paid'), 'Оплачено')
  assert.equal(paymentLabel(true, 'card', 'refunded'), 'Оформлен возврат')
})

test('неоплаченные отменённые и неуспешные платежи имеют нейтральную подпись', () => {
  for (const method of ['card', 'sbp', 'cash', 'invoice']) {
    assert.equal(paymentLabel(false, method, 'failed'), 'Не оплачено')
    assert.equal(paymentTextClass(false, 'failed'), 'text-muted')
    assert.equal(paymentLabel(false, method, 'pending', 'cancelled'), 'Не оплачено')
    assert.equal(paymentTextClass(false, 'pending', 'cancelled'), 'text-muted')
  }
  assert.equal(paymentLabel(false, undefined, undefined, 'cancelled'), 'Не оплачено')
  assert.equal(paymentLabel(false, 'cash', 'refunded', 'cancelled'), 'Оформлен возврат')
  assert.equal(paymentLabel(true, 'cash', 'paid', 'cancelled'), 'Оплачено')
  assert.equal(paymentTextClass(false, 'pending', 'confirmed'), 'text-warning')
})
