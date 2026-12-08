import { useRef, useState } from "react";
import { Api, today, Windows } from "./Calendar";

export type ManualService = {id: string; name: string; price_rub?: number | null; duration_minutes?: number | null};

export default function ManualBooking({ api, services, durations, horizon, demo, done, close }: {
  api: Api; services: ManualService[]; durations: Record<string, number>; horizon: number;
  demo: boolean; done: (id: string) => void; close: () => void;
}) {
  const [service, setService] = useState("");
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [price, setPrice] = useState("");
  const [minutes, setMinutes] = useState("");
  const [comment, setComment] = useState("");
  const [date, setDate] = useState(today);
  const [time, setTime] = useState("");
  const [valid, setValid] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const sending = useRef(false);
  const attempt = useRef({ key: "", details: "" });
  const ready = Boolean(service && Number.isInteger(Number(minutes)) && Number(minutes) >= 15 && Number(minutes) <= 720);
  const clearSlot = () => { setTime(""); setValid(false); };
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (sending.current || !ready || !valid || !name.trim()) return;
    sending.current = true;
    setBusy(true);
    setError("");
    try {
      const fields = { service_id: service, name, phone, price_rub: price === "" ? null : Number(price),
        minutes: Number(minutes), comment, requested_date: date, requested_time: time };
      const details = JSON.stringify(fields);
      if (attempt.current.details !== details) attempt.current = { details, key: crypto.randomUUID() };
      const booking = await api<{id: string}>("/api/admin/bookings", "POST", {
        ...fields, idempotency_key: attempt.current.key,
      });
      done(booking.id);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Не удалось сохранить запись."); }
    finally { sending.current = false; setBusy(false); }
  }
  return <section className="panel" aria-label="Ручная запись">
    <div className="heading-row"><h2>Добавить запись</h2><button disabled={busy} onClick={close}>Закрыть форму</button></div>
    <form onSubmit={submit}>
      <label className="field">Имя клиента<input value={name} onChange={event => setName(event.target.value)} maxLength={80} required /></label>
      {!demo && <label className="field">Телефон, если есть<input type="tel" value={phone} onChange={event => setPhone(event.target.value)} maxLength={30} /></label>}
      <label className="field">Услуга<select value={service} onChange={event => {
        const id = event.target.value;
        setService(id);
        const item = services.find(option => option.id === id);
        setPrice(item?.price_rub?.toString() || "");
        setMinutes((durations[id] ?? item?.duration_minutes)?.toString() || "");
        clearSlot();
      }} required>
        <option value="">Выберите услугу</option>
        {services.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <div className="admin-fields">
        <label className="field">Стоимость, ₽<input type="number" step={1} min={0} max={10000000} value={price} onChange={event => setPrice(event.target.value)} /></label>
        <label className="field">Длительность, мин<input type="number" step={1} min={15} max={720} value={minutes} onChange={event => {setMinutes(event.target.value); clearSlot();}} required /></label>
      </div>
      {ready && <Windows api={api} url={`/api/admin/availability?service_id=${encodeURIComponent(service)}&day=${date}&minutes=${minutes}`}
        date={date} selectDate={value => {setDate(value); clearSlot();}} horizon={horizon}
        value={time} select={setTime} onValid={setValid} />}
      {!demo && <label className="field">Комментарий для себя<textarea value={comment} onChange={event => setComment(event.target.value)} maxLength={500} /></label>}
      <p className="caption">Укажите телефон, только если клиент разрешил использовать его для связи о визите.</p>
      {error && <p className="error" role="alert">{error}</p>}
      <button className="primary" disabled={busy || !ready || !valid || !name.trim()}>Сохранить запись</button>
    </form>
  </section>;
}
