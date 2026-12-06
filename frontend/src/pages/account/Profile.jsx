import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import PageTitle from '../../components/admin/PageTitle.jsx'
import { api } from '../../utils/api.js'
import { useAuth } from '../../utils/auth.jsx'
import { formatDate } from '../../utils/format.js'

export default function Profile() {
  const { user, setUser, logout } = useAuth()
  const navigate = useNavigate()
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  async function save(event) {
    event.preventDefault()
    const form = event.currentTarget
    const values = Object.fromEntries(new FormData(form))
    const body = {}
    for (const key of ['full_name', 'email', 'phone']) {
      if (values[key].trim() !== (user[key] || '')) body[key] = values[key].trim() || null
    }
    if (values.password) {
      if (!values.current_password) return setMessage('Введи текущий пароль')
      body.password = values.password
      body.current_password = values.current_password
    }
    setBusy(true)
    try {
      setUser(await api('/auth/me', { method: 'PATCH', body }))
      form.elements.password.value = ''
      form.elements.current_password.value = ''
      setMessage('Изменения сохранены')
    } catch (e) {
      setMessage(e.message)
    } finally {
      setBusy(false)
    }
  }
  async function remove() {
    if (!window.confirm('Удалить аккаунт и его данные? Восстановить их через сайт нельзя.')) return
    setBusy(true)
    try {
      await api('/auth/me', { method: 'DELETE' })
      logout()
      navigate('/', { replace: true })
    } catch (e) {
      setMessage(e.message)
      setBusy(false)
    }
  }
  return (
    <div>
      <PageTitle title="Профиль" />
      <form onSubmit={save} className="mt-6 rounded-2xl border border-line bg-white p-6">
        <fieldset disabled={busy} className="grid gap-4 sm:grid-cols-2">
          {[
            ['full_name', 'Имя и фамилия', 'text'],
            ['email', 'Email', 'email'],
            ['phone', 'Телефон', 'tel'],
            ['current_password', 'Текущий пароль', 'password'],
            ['password', 'Новый пароль', 'password'],
          ].map(([key, label, type]) => (
            <label key={key} className="grid gap-1 text-sm font-bold">
              {label}
              <input
                className="rounded-xl border border-line p-3"
                type={type}
                name={key}
                required={['email', 'full_name'].includes(key)}
                minLength={key === 'password' ? 6 : key === 'full_name' ? 2 : undefined}
                autoComplete={
                  key === 'password' ? 'new-password' : key === 'current_password' ? 'current-password' : undefined
                }
                defaultValue={user[key] || ''}
              />
            </label>
          ))}
        </fieldset>
        <p className="my-4 text-muted">С нами с {formatDate(user.created_at)}</p>
        <button disabled={busy} className="rounded-xl bg-accent px-5 py-3 font-bold text-white">
          Сохранить
        </button>
        <button disabled={busy} type="button" className="ml-4 text-danger" onClick={remove}>
          Удалить аккаунт
        </button>
        <p className="mt-2" role="status">
          {message}
        </p>
      </form>
    </div>
  )
}
