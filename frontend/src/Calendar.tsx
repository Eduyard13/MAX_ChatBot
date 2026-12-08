import { useEffect, useState } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";

export const DAY = 86400000;
export const dateMoscow = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Europe/Moscow", year: "numeric", month: "2-digit", day: "2-digit",
});
const month = new Intl.DateTimeFormat("ru-RU", { month: "long", year: "numeric", timeZone: "UTC" });
export const days = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
export const today = () => dateMoscow.format(new Date());
export const millis = (day: string) => Date.parse(day + "T00:00:00Z");
export const iso = (value: number) => new Date(value).toISOString().slice(0, 10);
export function weekOf(day: string) {
  const ms = millis(day);
  return ms - ((new Date(ms).getUTCDay() + 6) % 7) * DAY;
}
export type Api = <T>(url: string, method?: string, payload?: object) => Promise<T>;

type CalendarProps = { date: string; select: (date: string) => void; horizon: number; history?: boolean; };
export function Calendar({ date, select, horizon, history }: CalendarProps) {
  const [week, setWeek] = useState(() => weekOf(date));
  useEffect(() => { setWeek(weekOf(date)); }, [date]);
  const last = millis(today()) + horizon * DAY;
  return <section className="calendar panel" aria-label="Календарь по московскому времени">
    <div className="month">
      <button aria-label="Предыдущая неделя" disabled={!history && week <= weekOf(today())} onClick={() => setWeek(week - 7 * DAY)}><ChevronLeft /></button>
      <span>{month.format(week + 3 * DAY)}</span>
      <button aria-label="Следующая неделя" disabled={week + 7 * DAY > last} onClick={() => setWeek(week + 7 * DAY)}><ChevronRight /></button>
    </div>
    <div className="calendar-grid">{days.map((label, index) => {
      const ms = week + index * DAY;
      const value = iso(ms);
      return <div key={label}><small>{label}</small>
        <button aria-label={value} aria-pressed={value === date} className={value === date ? "active" : ""}
          disabled={(!history && value < today()) || ms > last}
          onClick={() => select(value)}>{Number(value.slice(-2))}</button>
      </div>;
    })}</div>
  </section>;
}

type Slots = { times: string[]; minutes: number | null; state: "available" | "request" };
export function Windows({ api, url, date, selectDate, horizon, value, select, onValid, paused }: Omit<CalendarProps, "select"> & {
  api: Api; url: string; select: (time: string) => void; selectDate: CalendarProps["select"]; value: string; onValid?: (valid: boolean) => void; paused?: boolean;
}) {
  const [result, setResult] = useState<{ url: string; data?: Slots; error?: string }>();
  const [retry, setRetry] = useState(0);
  const loaded = result?.url === url ? result : undefined;
  useEffect(() => {
    if (paused) return;
    let active = true;
    setResult(undefined);
    api<Slots>(url).then(data => {
      if (active) setResult({url, data});
    }).catch(error => {
      if (active) setResult({url, error: error.message || "Не удалось загрузить время."});
    });
    return () => { active = false; };
  }, [url, retry, paused]);
  useEffect(() => {
    onValid?.(Boolean(!paused && loaded?.data?.times.includes(value)));
  }, [loaded, value, paused]);
  return <>
    <Calendar date={date} select={selectDate} horizon={horizon} />
    {!paused && (!loaded ? <p role="status">Загружаем окна…</p> :
      loaded.error ? <div role="alert" className="error">{loaded.error} <button onClick={() => setRetry(retry + 1)}>Повторить</button></div> :
      !loaded.data?.times.length ? <p role="status">На этот день окон нет. Выберите другую дату.</p> :
      <>
        {loaded.data.state === "request" && <small>Пожелание времени. Доступность визита уточнит Елена.</small>}
        <div className="times" aria-label="Время по Москве">{loaded.data.times.map(time =>
          <button key={time} aria-pressed={time === value} className={time === value ? "active" : ""}
            onClick={() => select(time)}>{time}</button>)}</div>
      </>)}
  </>;
}
