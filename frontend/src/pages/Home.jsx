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

// границы для фильтра "Время" (часы начала слота)
const TIME_RANGES = {
  morning: [0, 12],
  day: [12, 17],
  evening: [17, 24],
}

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
    const p = { category: applied.category, date: applied.date }
    QUICK_FILTERS.filter((f) => quick.includes(f.key)).forEach((f) => {
      if (f.params) Object.assign(p, f.params)
    })
    p.features = quick.filter(key => ['cyclorama','daylight','makeup'].includes(key)).join(',')
    return p
  }, [applied.category, applied.date, quick])

  useEffect(() => {
    let ignore = false
    setLoading(true)
    setError('')
    api('/rooms', { params })
      .then(async (data) => {
        // Каталог отдаёт только четыре первых окна. Для фильтра по времени
        // берём полный день, иначе вечер скрывается за утренними слотами.
        if (applied.time) {
          const [from, to] = TIME_RANGES[applied.time]
          data = await Promise.all(data.map(async room => {
            const day = await api(`/rooms/${room.id}/available-slots`, {params: {date: applied.date}})
            const times = day.slots.filter(slot => {
              const hour = Number(slot.time.slice(0, 2))
              return slot.is_available && hour >= from && hour < to
            }).map(slot => slot.time)
            return {...room, today_available_slots: times}
          }))
          data = data.filter(room => room.today_available_slots.length > 0)
        }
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
  }, [params, applied.time, applied.date])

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
