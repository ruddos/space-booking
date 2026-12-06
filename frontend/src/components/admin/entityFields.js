import { CATEGORIES } from '../../utils/rooms.js'

const field = (key, label, options = {}) => ({ key, label, type: 'text', ...options })
const name = field('name', 'Название', { required: true, maxLength: 100 })
const active = field('is_active', 'Активно', { type: 'checkbox', initial: true })
const description = field('description', 'Описание', { type: 'textarea' })
const photo = field('image_url', 'Ссылка или путь к фотографии')
const number = (key, label, opts = {}) => field(key, label, { type: 'number', min: 0, ...opts })
const category = (options) => field('category', 'Категория', { options, required: true })
const serviceCategories = {
  equipment: 'Оборудование',
  assistant: 'Ассистенты',
  makeup: 'Грим и визаж',
  extra: 'Другое',
}

export const entities = {
  users: {
    title: 'Пользователи',
    main: 'full_name',
    fields: [
      field('full_name', 'Имя и фамилия', { required: true, minLength: 2, maxLength: 100 }),
      field('email', 'Email', { type: 'email', required: true }),
      field('phone', 'Телефон', { type: 'tel', maxLength: 20 }),
      field('password', 'Пароль', { type: 'password', minLength: 6, maxLength: 128 }),
      field('role', 'Роль', { options: { client: 'Клиент', admin: 'Администратор' } }),
    ],
  },
  rooms: {
    title: 'Площадки',
    main: 'name',
    fields: [
      name,
      category(Object.fromEntries(CATEGORIES.map((c) => [c.value, c.title]))),
      description,
      number('price_per_hour', 'Стоимость часа, ₽', { min: 1, required: true }),
      number('capacity', 'Вместимость, человек', { min: 1, required: true }),
      number('area', 'Площадь, м²', { min: 1 }),
      field('metro', 'Район'),
      field('address', 'Адрес'),
      photo,
      field('amenities', 'Удобства через запятую'),
      number('studio_id', 'Студия', { min: 1, lookup: '/admin/studios' }),
      active,
    ],
  },
  services: {
    title: 'Услуги',
    main: 'name',
    fields: [
      name,
      category(serviceCategories),
      number('price', 'Цена, ₽', { required: true }),
      field('is_per_hour', 'Почасовая оплата', { type: 'checkbox' }),
      description,
      active,
    ],
  },
  'promo-codes': {
    title: 'Промокоды',
    main: 'code',
    fields: [
      field('code', 'Код', { minLength: 2, maxLength: 50, required: true }),
      number('discount_percent', 'Скидка, %', { min: 1, max: 100, required: true }),
      number('max_discount', 'Максимальная скидка, ₽'),
      number('max_uses', 'Лимит использований', { min: 1, initial: 100, required: true }),
      active,
    ],
  },
  'blog/posts': {
    title: 'Блог',
    main: 'title',
    fields: [
      field('title', 'Заголовок', { minLength: 3, required: true }),
      field('category', 'Категория', { required: true, minLength: 2 }),
      field('read_time', 'Время чтения', { initial: '5 мин', required: true, maxLength: 30 }),
      { ...description, required: true, minLength: 5 },
      photo,
      field('is_featured', 'Главная статья', { type: 'checkbox' }),
    ],
  },
}

export function fieldValue(row, f) {
  if (f.key === 'amenities') return (row?.amenities || []).map((a) => a.name).join(', ')
  return row?.[f.key] ?? f.initial ?? (f.options ? Object.keys(f.options)[0] : f.type === 'checkbox' ? false : '')
}

export function formBody(fields, data, row) {
  const body = {}
  for (const f of fields) {
    const value = data[f.key]
    if (row && String(value) === String(fieldValue(row, f))) continue
    if (value === '' && (!row || f.type === 'password')) continue
    if (f.key === 'amenities')
      body[f.key] = value
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean)
    else if (f.type === 'number') body[f.key] = value === '' ? null : Number(value)
    else body[f.key] = value === '' ? null : value
  }
  return body
}
