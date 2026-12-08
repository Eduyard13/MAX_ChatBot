import { useEffect, useState } from "react";
import { Api, Calendar, DAY, dateMoscow, days, iso, today, weekOf, Windows } from "./Calendar";

type Booking = {
  id: string; service_id: string; service_name: string; price: string; status: string;
  version: number; competing?: boolean; requested_at: string | null; held_at: string | null; duration: number | null;
  contact_name: string; phone: string; contact_verified: boolean; mention: string | null; profile_name: string | null;
};
type Hours = {weekday: number; start: number; end: number};
type Exception = {id?: number; day: string; kind: "open" | "closed" | "busy"; start: number; end: number};
type Settings = {configured: boolean; step: number; hours: Hours[]; exceptions: Exception[]; durations: Record<string, number>};
const statuses: Record<string, string> = {
  requested: "Новая", confirmed: "Подтверждена", proposed: "Ожидает ответа", rejected: "Отклонена", cancelled: "Отменена",
};
const clock = (minute: number) => `${String(Math.floor(minute / 60)).padStart(2, "0")}:${String(minute % 60).padStart(2, "0")}`;
const when = (visit: string | null) => visit ? new Intl.DateTimeFormat("ru-RU", {
  dateStyle: "long", timeStyle: "short", timeZone: "Europe/Moscow",
}).format(new Date(visit)) + " (Москва)" : "Время подберём вместе";

function TimeSelect({ label, value, set, end }: {label: string; value: number; set: (minute: number) => void; end?: boolean}) {
  return <label className="field">{label}<select value={value}
    onChange={event => set(Number(event.target.value))}>
    {Array.from({ length: 97 }, (_, index) => index * 15).filter(time => end ? time > 0 : time < 1440)
      .map(time => <option value={time} key={time}>{clock(time)}</option>)}
  </select></label>;
}

export default function Admin({ api, bookingId, horizon, toClient, services }: {
  api: Api; bookingId?: string; horizon: number; toClient: () => void; services: {id: string; name: string}[];
}) {
  const [view, setView] = useState<"visits" | "schedule">("visits");
  const [rows, setRows] = useState<Booking[]>([]);
  const [settings, setSettings] = useState<Settings>();
  const [selected, setSelected] = useState<Booking>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState("all");
  const [period, setPeriod] = useState("all");
  const [date, setDate] = useState(today);
  const [query, setQuery] = useState("");
  const [draft, setDraft] = useState<"propose" | "reject" | "admin_cancel">();
  const [minutes, setMinutes] = useState("");
  const [proposedDay, setProposedDay] = useState(today);
  const [time, setTime] = useState("");
  const [valid, setValid] = useState(false);
  const [hour, setHour] = useState<Hours>({weekday: 0, start: 600, end: 1200});
  const [exception, setException] = useState<Exception>({day: today(), kind: "closed", start: 600, end: 720});
  const [durationService, setDurationService] = useState("");
  const [duration, setDuration] = useState("");

  const refresh = async () => {
    const [bookings, hours] = await Promise.all([api<Booking[]>("/api/admin/bookings"), api<Settings>("/api/admin/calendar")]);
    setRows(bookings);
    setSettings(hours);
  };
  function chooseBooking(row: Booking) {
    setSelected(row); setDraft(undefined); setMinutes(row.duration?.toString() || "");
    setTime(""); setValid(false); setError("");
  }
  useEffect(() => {
    void refresh().then(async () => {
      if (bookingId) {
        const row = await api<Booking>("/api/admin/bookings/" + bookingId);
        chooseBooking(row);
        setDraft("propose");
      }
    }).catch(reason => setError(reason.message));
  }, [bookingId]);

  async function perform(task: () => Promise<unknown>) {
    if (busy) return;
    setBusy(true); setError("");
    try { await task(); } catch (reason) { setError(reason instanceof Error ? reason.message : "Не удалось выполнить действие."); }
    finally { setBusy(false); }
  }
  async function change(action: string) {
    if (!selected) return;
    await perform(async () => {
      const row = await api<Booking>("/api/admin/bookings/" + selected.id, "POST", {
        action, version: selected.version,
        ...(minutes ? {minutes: Number(minutes)} : {}),
        ...(action === "propose" ? {requested_date: proposedDay, requested_time: time} : {}),
      });
      chooseBooking(row);
      setRows(current => current.map(item => item.id === row.id ? row : item));
    });
  }
  function inPeriod(row: Booking) {
    if (period === "all") return true;
    return [row.requested_at, row.held_at].some(visit => {
      if (!visit) return false;
      const day = dateMoscow.format(new Date(visit));
      return period === "day" ? day === date : day >= iso(weekOf(date)) && day <= iso(weekOf(date) + DAY * 6);
    });
  }
  const visible = rows.filter(row => inPeriod(row) && (filter === "all" ||
    (filter === "past" ? ["cancelled", "rejected"].includes(row.status) ||
        Boolean(row.requested_at && Date.parse(row.requested_at) < Date.now()) : row.status === filter)) &&
    (row.contact_name || "").toLowerCase().includes(query.trim().toLowerCase()));
  const countToday = rows.filter(row => (row.held_at || row.requested_at)?.slice(0, 10) === today()
    && !["cancelled", "rejected"].includes(row.status)).length;
  return <main className="admin-page">
    <div className="heading-row"><h1>Мои записи</h1><button onClick={toClient}>Режим клиента</button></div>
    <div className="actions">
      <button aria-pressed={view === "visits"} onClick={() => setView("visits")}>Заявки и визиты</button>
      <button aria-pressed={view === "schedule"} onClick={() => setView("schedule")}>Рабочий график</button>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    {view === "visits" && <>
      <div className="admin-counts">
        <div className="panel"><strong>{rows.filter(row => row.status === "requested").length}</strong><small>Новые</small></div>
        <div className="panel"><strong>{countToday}</strong><small>Сегодня</small></div>
        <div className="panel"><strong>{rows.filter(row => (row.status === "confirmed" || row.held_at)
          && Date.parse(row.held_at || row.requested_at || "") > Date.now()).length}</strong><small>Предстоящие</small></div>
      </div>
      {selected && <section className="panel admin-card">
        <div className="heading-row"><h2>{selected.service_name}</h2><button onClick={() => {setSelected(undefined); setDraft(undefined);}}>Закрыть</button></div>
        <p><strong>{selected.price} · {statuses[selected.status]}</strong></p>
        <p>{when(selected.requested_at)} · {selected.duration ? `${selected.duration} мин` : "Длительность уточняется"}</p>
        {selected.held_at && <p>Исходный визит сохранён: {when(selected.held_at)}</p>}
        <p>{selected.contact_name || "Имя не указано"}
          {selected.mention && <> · <a href={selected.mention}>{selected.profile_name || "Профиль MAX"}</a></>}
        </p>
        <p>{selected.phone ? <a href={"tel:" + selected.phone}>{selected.phone}</a> : "Контакт не предоставлен"}
          {selected.contact_verified && " · подтверждён MAX"}</p>
        {["requested", "confirmed", "proposed"].includes(selected.status) && <label className="field">Длительность визита, мин
          <input type="number" min={15} max={720} value={minutes} onChange={event => {setMinutes(event.target.value); setValid(false);}} />
        </label>}
        {!draft && <div className="actions">
          {selected.status === "requested" && selected.requested_at && <button disabled={busy} onClick={() => void change("confirm")}>Подтвердить запись</button>}
          {["requested", "confirmed"].includes(selected.status) && <button onClick={() => {setDraft("propose"); setProposedDay(today()); setTime(""); setValid(false);}}>Предложить другое время</button>}
          {["requested", "proposed"].includes(selected.status) && <button onClick={() => setDraft("reject")}>Отклонить заявку</button>}
          {selected.status === "confirmed" && <>
            <button disabled={busy || !minutes} onClick={() => void change("duration")}>Сохранить длительность</button>
            <button onClick={() => setDraft("admin_cancel")}>Отменить запись</button>
          </>}
        </div>}
        {draft === "propose" && <>
          <h3>Предложение нового времени</h3>
          <Windows api={api} url={`/api/admin/bookings/${selected.id}/availability?day=${proposedDay}${minutes ? "&minutes=" + encodeURIComponent(minutes) : ""}`}
            date={proposedDay} selectDate={value => {setProposedDay(value); setTime(""); setValid(false);}}
            horizon={horizon} value={time} select={setTime} onValid={setValid} />
          {valid && <p>Сейчас: {when(selected.requested_at)}. Предложение: {proposedDay} · {time} (Москва).</p>}
          <button className="primary" disabled={!valid || busy} onClick={() => void change("propose")}>Отправить предложение</button>
        </>}
        {draft && draft !== "propose" && <button className="primary" disabled={busy} onClick={() => void change(draft)}>
          {draft === "reject" ? "Да, отклонить заявку" : "Да, отменить запись"}
        </button>}
        {draft && <button onClick={() => {setDraft(undefined); setTime(""); setValid(false);}}>Назад без сохранения</button>}
      </section>}
      <div className="admin-fields">
        <label className="field">Период<select value={period} onChange={event => setPeriod(event.target.value)}>
          <option value="all">Все даты</option><option value="day">День</option><option value="week">Неделя</option>
        </select></label>
        <label className="field">Статус<select value={filter} onChange={event => setFilter(event.target.value)}>
          <option value="all">Все</option>{Object.entries(statuses).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
          <option value="past">История</option>
        </select></label>
      </div>
      {period !== "all" && <Calendar date={date} select={setDate} horizon={horizon} history />}
      <label className="field">Поиск по имени<input value={query} onChange={event => setQuery(event.target.value)} /></label>
      <button disabled={busy} onClick={() => void perform(refresh)}>Обновить список</button>
      {visible.map(row => <button key={row.id} className="entry panel" onClick={() => chooseBooking(row)}>
        <span><strong>{row.service_name}</strong><small>{row.contact_name} · {statuses[row.status]}</small><small>{when(row.requested_at)}</small>{row.competing && <small>Есть другие заявки на этот интервал</small>}</span>
      </button>)}
      {!visible.length && <p>Записей по этим условиям нет.</p>}
    </>}
    {view === "schedule" && settings && <>
      <section className="panel">
        <h2>Рабочие часы</h2>
        {!settings.configured && <p>График пока не задан. Клиенты могут указать пожелания времени.</p>}
        <label className="field">Шаг окон<select value={settings.step} onChange={event => setSettings({...settings, step: Number(event.target.value)})}>
          {[15, 30, 45, 60, 90, 120].map(value => <option key={value} value={value}>{value} мин</option>)}
        </select></label>
        {settings.hours.map((item, index) => <div className="heading-row" key={index}>
          <span>{days[item.weekday]} · {clock(item.start)}–{clock(item.end)}</span>
          <button onClick={() => setSettings({...settings, hours: settings.hours.filter((_, n) => n !== index)})}>Убрать</button>
        </div>)}
        <label className="field">День недели<select value={hour.weekday} onChange={event => setHour({...hour, weekday: Number(event.target.value)})}>
          {days.map((name, index) => <option key={name} value={index}>{name}</option>)}
        </select></label>
        <div className="admin-fields">
          <TimeSelect label="Начало рабочих часов" value={hour.start} set={start => setHour({...hour, start})} />
          <TimeSelect label="Конец рабочих часов" value={hour.end} set={end => setHour({...hour, end})} end />
        </div>
        <button disabled={hour.start >= hour.end} onClick={() => setSettings({...settings, hours: [...settings.hours, hour]})}>Добавить рабочий интервал</button>
        <button className="primary" disabled={busy} onClick={() => void perform(async () => {
          await api("/api/admin/calendar", "POST", {step: settings.step, hours: settings.hours}); await refresh();
        })}>Сохранить график</button>
      </section>
      <section className="panel">
        <h2>Исключения и занятость</h2>
        <Calendar date={exception.day} select={day => setException({...exception, day})} horizon={horizon} />
        <label className="field">Тип<select value={exception.kind} onChange={event => setException({...exception, kind: event.target.value as Exception["kind"]})}>
          <option value="closed">Закрыть интервал</option><option value="open">Открыть дополнительный интервал</option><option value="busy">Отметить внешнюю занятость</option>
        </select></label>
        <div className="admin-fields">
          <TimeSelect label="Начало исключения" value={exception.start} set={start => setException({...exception, start})} />
          <TimeSelect label="Конец исключения" value={exception.end} set={end => setException({...exception, end})} end />
        </div>
        <div className="actions">
          <button disabled={busy || exception.start >= exception.end} onClick={() => void perform(async () => {
            await api("/api/admin/calendar/exception", "POST", exception); await refresh();
          })}>Сохранить интервал</button>
          <button disabled={busy} onClick={() => void perform(async () => {
            await api("/api/admin/calendar/exception", "POST", {...exception, kind: "closed", start: 0, end: 1440}); await refresh();
          })}>Закрыть весь день</button>
        </div>
        {settings.exceptions.map(item => <div className="heading-row" key={item.id}>
          <small>{item.day} · {clock(item.start)}–{clock(item.end)} · {({open: "Открыто", closed: "Закрыто", busy: "Занято"})[item.kind]}</small>
          <button disabled={busy} onClick={() => void perform(async () => {
            await api("/api/admin/calendar/exception/" + item.id, "DELETE", {}); await refresh();
          })}>Убрать</button>
        </div>)}
      </section>
      <section className="panel">
        <h2>Длительности услуг</h2>
        <label className="field">Услуга<select value={durationService} onChange={event => {
          setDurationService(event.target.value); setDuration(settings.durations[event.target.value]?.toString() || "");
        }}>
          <option value="">Выберите услугу</option>{services.map(service => <option key={service.id} value={service.id}>{service.name}</option>)}
        </select></label>
        <label className="field">Минуты<input type="number" min={15} max={720} value={duration} onChange={event => setDuration(event.target.value)} /></label>
        <button className="primary" disabled={!durationService || busy} onClick={() => void perform(async () => {
          await api("/api/admin/calendar/duration/" + durationService, "POST", {minutes: duration ? Number(duration) : null}); await refresh();
        })}>Сохранить длительность услуги</button>
      </section>
    </>}
  </main>;
}
