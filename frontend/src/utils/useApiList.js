import { useEffect, useState } from 'react'
import { api } from './api.js'

export function useApiList(path, params = {}) {
  const [revision, setRevision] = useState(0)
  const [state, setState] = useState({ items: [], loading: true, error: '' })
  const query = JSON.stringify(params)
  useEffect(() => {
    let current = true
    setState({ items: [], loading: true, error: '' })
    api(path, { params: JSON.parse(query) })
      .then((items) => current && setState({ items, loading: false, error: '' }))
      .catch((e) => current && setState({ items: [], loading: false, error: e.message }))
    return () => {
      current = false
    }
  }, [path, query, revision])
  return { ...state, reload: () => setRevision((n) => n + 1) }
}
