import test from 'node:test'
import assert from 'node:assert/strict'
import { entities, fieldValue, formBody } from '../src/components/admin/entityFields.js'

function values(resource, row) {
  return Object.fromEntries(entities[resource].fields.map((f) => [f.key, fieldValue(row, f)]))
}

test('изменение имени клиента не отправляет роль и пустой пароль', () => {
  const row = { full_name: 'Первое имя', email: 'user@example.ru', role: 'admin' }
  const data = { ...values('users', row), full_name: 'Новое имя' }
  assert.deepEqual(formBody(entities.users.fields, data, row), { full_name: 'Новое имя' })
})

test('можно очистить удобства площадки и выключить её показ', () => {
  const row = { amenities: [{ name: 'Wi-Fi' }], is_active: true }
  const data = { ...values('rooms', row), amenities: '', is_active: false }
  assert.deepEqual(formBody(entities.rooms.fields, data, row), { amenities: [], is_active: false })
})

test('нулевая цена и разовая оплата сохраняются при создании услуги', () => {
  const data = { ...values('services'), name: 'Штатив', price: '0' }
  assert.deepEqual(formBody(entities.services.fields, data), {
    name: 'Штатив',
    category: 'equipment',
    price: 0,
    is_per_hour: false,
    is_active: true,
  })
})
