export default function FilterChips({ chips }) {
  if (!chips.length) return null
  return (
    <div className="mb-5 flex flex-wrap gap-2">
      {chips.map((c) => (
        <span
          key={c.label}
          className="flex h-[47px] items-center gap-2 rounded-[23px] border border-line bg-white pr-2.5 pl-4 text-[14px] font-semibold"
        >
          {c.label}
          <button
            type="button"
            onClick={c.remove}
            aria-label={`Убрать фильтр ${c.label}`}
            className="grid size-[27px] place-items-center rounded-full bg-[#f0f0f4] hover:bg-line"
          >
            ×
          </button>
        </span>
      ))}
    </div>
  )
}
