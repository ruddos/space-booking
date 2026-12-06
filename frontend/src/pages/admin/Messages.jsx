import { useState } from 'react'
import PageTitle from '../../components/admin/PageTitle.jsx'
import { api } from '../../utils/api.js'
import { useApiList } from '../../utils/useApiList.js'

export default function Messages() {
  const [search, setSearch] = useState('')
  const [error, setError] = useState('')
  const { items, loading, error: loadError, reload } = useApiList('/admin/contact-messages', { search })
  async function remove(id) {
    if (!window.confirm('Удалить обращение?')) return
    try {
      await api('/admin/contact-messages/' + id, { method: 'DELETE' })
      setError('')
      reload()
    } catch (e) {
      setError(e.message)
    }
  }
  return (
    <div>
      <PageTitle title="Обращения" />
      <input
        className="my-4 rounded-xl border border-line p-3"
        aria-label="Поиск обращений"
        placeholder="Поиск обращений"
        value={search}
        onChange={(e) => setSearch(e.target.value)}
      />
      <p role="status">{error || loadError || (loading ? 'Загрузка…' : !items.length ? 'Обращений нет' : '')}</p>
      {items.map((m) => (
        <article key={m.id} className="mb-3 rounded-xl border border-line bg-white p-4">
          <h2 className="font-bold">{m.topic}</h2>
          <p>
            {m.name} · {m.email}
          </p>
          <p className="my-3 whitespace-pre-wrap">{m.message}</p>
          <button className="text-danger" onClick={() => remove(m.id)}>
            Удалить
          </button>
        </article>
      ))}
    </div>
  )
}
