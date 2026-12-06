import test from 'node:test'
import assert from 'node:assert/strict'
import { canCancelBooking, canReviewBooking } from '../src/utils/bookings.js'

const booking = {status: 'confirmed', is_paid: true, start_time: '2026-12-10T18:00:00', end_time: '2026-12-10T20:00:00'}
const at = time => new Date(`2026-12-10T${time}:00`).getTime()

test('клиент может отменить бронь только до начала аренды', () => {
  assert.equal(canCancelBooking(booking, at('17:59')), true)
  assert.equal(canCancelBooking(booking, at('18:00')), false)
  assert.equal(canCancelBooking(booking, at('19:00')), false)
  assert.equal(canCancelBooking({...booking, status: 'cancelled'}, at('17:59')), false)
})

test('отзыв доступен только после окончания оплаченной брони', () => {
  assert.equal(canReviewBooking(booking, at('19:59')), false)
  assert.equal(canReviewBooking(booking, at('20:00')), true)
  assert.equal(canReviewBooking({...booking, status: 'completed', is_paid: false}, at('21:00')), false)
  assert.equal(canReviewBooking({...booking, status: 'cancelled'}, at('21:00')), false)
  assert.equal(canReviewBooking({...booking, has_review: true}, at('21:00')), false)
})
