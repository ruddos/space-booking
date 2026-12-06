import { useEffect, useMemo, useState } from 'react'
import Footer from '../components/Footer.jsx'
import Categories from '../components/home/Categories.jsx'
import FreeToday from '../components/home/FreeToday.jsx'
import Hero from '../components/home/Hero.jsx'
import HowItWorks from '../components/home/HowItWorks.jsx'
import Owners from '../components/home/Owners.jsx'
import Reviews from '../components/home/Reviews.jsx'
import { QUICK_FILTERS } from '../components/home/SearchBar.jsx'
import { api } from '../utils/api.js'
import { useFavorites } from '../utils/useFavorites.js'
import { isoDate } from '../utils/format.js'

const emptyFilters = () => ({ category: '', time: '', date: isoDate() })

export default function Home() {

  const [allRooms, setAllRooms] = useState([])
  const [rooms, setRooms] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const [filters, setFilters] = useState(emptyFilters)
  const [applied, setApplied] = useState(emptyFilters)
  const [quick, setQuick] = useState([])
  const { favorites, toggleFavorite } = useFavorites()

  const filtered = Boolean(applied.category || applied.time || quick.length || applied.date !== isoDate())

  useEffect(() => {
    api('/rooms').then(setAllRooms).catch(() => setAllRooms([]))
  }, [])

  // параметры запроса: категория + быстрые фильтры-чипсы
  const params = useMemo(() => {
    const p = { category: applied.category, date: applied.date, time_of_day: applied.time }
    QUICK_FILTERS.filter((f) => quick.includes(f.key)).forEach((f) => {
      if (f.params) Object.assign(p, f.params)
    })
    p.features = quick.filter(key => ['cyclorama','daylight','makeup'].includes(key)).join(',')
    return p
  }, [applied.category, applied.date, applied.time, quick])

  useEffect(() => {
    let ignore = false
    setLoading(true)
    setError('')
    api('/rooms', { params })
      .then((data) => {
        if (!ignore) setRooms(data)
      })
      .catch((e) => {
        if (!ignore) setError(e.message)
      })
      .finally(() => {
        if (!ignore) setLoading(false)
      })
    return () => {
      ignore = true
    }
  }, [params])

  const visibleRooms = filtered ? rooms : rooms.slice(0, 4)

  // в hero показываем зал, у которого есть свободные окна сегодня
  const featured = allRooms.find((r) => r.today_available_slots.length) || allRooms[0]

  function scrollToResults() {
    document.getElementById('free-today')?.scrollIntoView()
  }

  function search() {
    setApplied(filters)
    scrollToResults()
  }

  function selectCategory(category) {
    const next = { ...filters, category }
    setFilters(next)
    setApplied(next)
    scrollToResults()
  }

  function toggleQuick(key) {
    setQuick((q) => (q.includes(key) ? q.filter((k) => k !== key) : [...q, key]))
  }

  function reset() {
    setFilters(emptyFilters())
    setApplied(emptyFilters())
    setQuick([])
  }

  return (
    <>
      <Hero
        rooms={allRooms}
        featured={featured}
        filters={filters}
        onFiltersChange={setFilters}
        onSearch={search}
        quick={quick}
        onQuickToggle={toggleQuick}
      />
      <main>
        <Categories rooms={allRooms} onSelect={selectCategory} />
        <FreeToday
          date={applied.date}
          rooms={visibleRooms}
          loading={loading}
          error={error}
          filtered={filtered}
          onReset={reset}
          favorites={favorites}
          onFavorite={toggleFavorite}
        />
        <HowItWorks />
        <Owners />
        <Reviews />
      </main>
      <Footer />
    </>
  )
}
