import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowLeft,
  CalendarDays,
  ChevronRight,
  Clock,
  LayoutGrid,
  Home,
  MapPin,
  Search,
  UserRound,
  X,
} from "lucide-react";
import studio from "../../data/studio.json";
import "./style.css";
import Admin from "./Admin";
import { today, Windows } from "./Calendar";

type Route = "home" | "services" | "booking" | "profile" | "admin";
type Service = {
  id: string;
  name: string;
  category_id: string;
  display_price: string;
  note: string | null;
  duration_note: string | null;
  specialist_id: string | null;
  price_rub: number | null;
  price_status: string;
};
type Category = { id: string; name: string };
type Photo = { id: string; path: string };
type Catalog = {
  services: Service[];
  categories: Category[];
  price_disclaimer: string;
};
type Entry = {
  id: string;
  service_id: string;
  service_name: string;
  status: "requested" | "proposed" | "confirmed" | "cancelled" | "rejected";
  version: number;
  price: string;
  requested_at: string | null;
  held_at?: string | null;
  notifications: string;
};
type Preferences = { contact: boolean; notifications: boolean };
type Contact = { masked: string; verified: boolean };
type Profile = { display_name: string; first_name: string; last_name: string; contact: Contact | null; avatar_url?: string | null; avatar_status?: "available" | "blocked_source" | "not_provided" };
let access = "";
let sessionGeneration = 0;
let authQueue = Promise.resolve();
class StaleSession extends Error {}

function assertSession(generation: number) {
  if (generation !== sessionGeneration) throw new StaleSession();
}

function readFavorites(scope: string): string[] {
  try {
    const values: unknown = JSON.parse(localStorage.getItem("elenium-favorites:" + scope) || "[]");
    return Array.isArray(values) ? values.filter((value) => typeof value === "string") : [];
  } catch {
    return [];
  }
}

type Bridge = {
  initData?: string;
  requestContact?: () => Promise<{
    phone?: string | number;
    authDate?: string | number;
    hash?: string;
    error?: {code?: string};
  }>;
  openMaxLink?: (url: string) => void;
  initDataUnsafe?: { start_param?: string };
  ready?: () => void;
  BackButton?: {
    show: () => void;
    hide: () => void;
    onClick: (fn: () => void) => void;
    offClick: (fn: () => void) => void;
  };
};
const bridge = () => (window as Window & { WebApp?: Bridge }).WebApp;
const tabs = [
  { id: "home", label: "Главная", icon: Home },
  { id: "services", label: "Услуги", icon: LayoutGrid },
  { id: "booking", label: "Запись", icon: CalendarDays },
  { id: "profile", label: "Профиль", icon: UserRound },
] as const;
const logo = "/assets/approved-logo.webp";
const titles = {
  requested: "Ожидает согласования",
  proposed: "Предложено другое время",
  rejected: "Отклонена",
  confirmed: "Визит подтверждён",
  cancelled: "Отменена",
};
const readable = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Europe/Moscow",
  dateStyle: "long",
  timeStyle: "short",
});
const cards = [
  { id: "cuts", name: "Умные стрижки" },
  { id: "color", name: "Окрашивание" },
  { id: "care", name: "Уход за волосами" },
];
async function api<T>(
  url: string,
  method = "GET",
  payload?: object,
): Promise<T> {
  const generation = sessionGeneration;
  const response = await fetch(url, {
    method,
    headers: { ...(payload ? { "Content-Type": "application/json" } : {}),
      ...(access ? { "X-Elenium-Session": access } : {}) },
    body: payload ? JSON.stringify(payload) : undefined,
  });
  const body = await response.json();
  assertSession(generation);
  if (response.status === 401 && !url.startsWith("/api/auth/")) {
    window.dispatchEvent(new Event("elenium-session-ended"));
    throw new StaleSession();
  }
  if (!response.ok)
    throw new Error(body.message || "Не удалось выполнить запрос.");
  return body as T;
}

function initialRoute(): Route {
  const value =
    bridge()?.initDataUnsafe?.start_param ||
    new URLSearchParams(location.search).get("startapp") ||
    location.pathname.slice(1);
  if (value === "admin" || /^adminv?_[0-9a-f]{16}$/.test(value)) return "admin";
  return tabs.find((tab) => tab.id === value)?.id || "home";
}

function App() {
  const [route, setRoute] = useState<Route>(initialRoute);
  const [isAdmin, setIsAdmin] = useState(false);
  const administratorOpened = useRef("");
  const launchTarget = bridge()?.initDataUnsafe?.start_param || "";
  const adminBooking = /^adminv?_([a-f0-9]{16})$/.exec(launchTarget)?.[1];
  const [catalog, setCatalog] = useState<Catalog>();
  const [media, setMedia] = useState<{
    photos: Photo[];
    category_visuals: Record<string, string | null>;
  }>();
  const [demo, setDemo] = useState(true);
  const [horizon, setHorizon] = useState(6);
  const [profile, setProfile] = useState<Profile>();
  const [contactEdit, setContactEdit] = useState(false);
  const [manualPhone, setManualPhone] = useState(false);
  const [preferences, setPreferences] = useState<Preferences>({ contact: false, notifications: false });
  const [requestPermission, setRequestPermission] = useState(false);
  const [favoritesScope, setFavoritesScope] = useState("");
  const [favorites, setFavorites] = useState<string[]>([]);
  const [failedAvatar, setFailedAvatar] = useState("");
  const [loading, setLoading] = useState(true);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState("");
  const [category, setCategory] = useState("cuts");
  const [query, setQuery] = useState("");
  const [allCuts, setAllCuts] = useState(false);
  const [detail, setDetail] = useState<Service>();
  const [choose, setChoose] = useState(false);
  const [service, setService] = useState<Service>();
  const [date, setDate] = useState(today);
  const [slot, setSlot] = useState("");
  const [validSlot, setValidSlot] = useState(false);
  const [flexible, setFlexible] = useState(false);
  const [summary, setSummary] = useState(false);

  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [proof, setProof] = useState<{ authDate: string; hash: string }>();
  const [entries, setEntries] = useState<Entry[]>([]);
  const [editing, setEditing] = useState<Entry>();
  const [success, setSuccess] = useState<Entry>();
  const [selected, setSelected] = useState<Entry>();
  const [cancel, setCancel] = useState<Entry>();
  const [off, setOff] = useState(false);
  const [photo, setPhoto] = useState<Photo>();
  const [busy, setBusy] = useState(false);
  const draft = useRef({ key: crypto.randomUUID(), signature: "" });
  const pending = useRef(false);
  const scroll = useRef<Record<string, number>>({});
  const specialist = studio.specialist;
  const report = (reason: unknown) => {
    if (!(reason instanceof StaleSession))
      setError(reason instanceof Error ? reason.message : "Не удалось выполнить запрос.");
  };
  const pictures = (id: string) => media?.photos.find((item) => item.id === id);
  const visual = (id: string) => pictures(media?.category_visuals[id] || "");
  const img = (item: Photo | undefined) =>
    item ? { backgroundImage: `url(/${item.path})` } : undefined;
  const launch = useRef("");
  const load = async () => {
    try {
      const requestAccess = access;
      const result = await api<Entry[]>("/api/bookings");
      if (requestAccess !== access) return;
      setEntries(result);
      setSelected((value) => value ? result.find((item) => item.id === value.id) : undefined);
    } catch (reason) { report(reason); }
  };

  async function bootstrap() {
    const generation = ++sessionGeneration;
    access = "";
    setFavoritesScope("");
    setFavorites([]);
    setFailedAvatar("");
    setDetail(undefined);
    setService(undefined);
    setOff(false);
    setSlot("");
    setFlexible(false);
    setManualPhone(false);
    setBusy(false);
    pending.current = false;
    draft.current = {key: crypto.randomUUID(), signature: ""};
    setReady(false);
    setPreferences({contact: false, notifications: false});
    setRequestPermission(false);
    setIsAdmin(false);
    setEntries([]);
    setSelected(undefined);
    setEditing(undefined);
    setCancel(undefined);
    setSummary(false);
    setSuccess(undefined);
    setContactEdit(false);
    setName("");
    setPhone("");
    setProof(undefined);
    setProfile(undefined);
    setLoading(true);
    setError("");
    const initData = bridge()?.initData || "";
    launch.current = initData;
    try {
      const [data, config, photos] = await Promise.all([
        api<Catalog>("/api/catalog"),
        api<{ demo: boolean; horizon: number; booking_enabled: boolean }>("/api/config"),
        api<NonNullable<typeof media>>("/api/media"),
      ]);
      setCatalog(data);
      setDemo(config.demo);
      setHorizon(config.horizon);
      setMedia(photos);
      const authenticate = authQueue.then(async () => {
        assertSession(generation);
        if (initData) {
          const session = await api<{access?: string; profile?: Profile; favorites_scope?: string; role?: string}>(
            "/api/auth/max", "POST", { init_data: initData });
          access = session.access || "";
          const admin = session.role === "admin";
          setIsAdmin(admin);
          if (!admin) {
            administratorOpened.current = "";
            setRoute(current => current === "admin" ? "home" : current);
          }
          if (admin && administratorOpened.current !== session.favorites_scope) {
            administratorOpened.current = session.favorites_scope || "admin";
            if (!launchTarget || launchTarget.startsWith("admin")) setRoute("admin");
          }
          setProfile(session.profile);
          if (session.profile) setPreferences(await api<Preferences>("/api/profile/preferences"));
          setName(session.profile?.display_name || "");
          const scope = session.favorites_scope || "";
          setFavoritesScope(scope);
          setFavorites(scope ? readFavorites(scope) : []);
          return true;
        }
        if (config.demo && config.booking_enabled) {
          await api("/api/auth/demo", "POST", {});
          return true;
        }
        return false;
      });
      authQueue = authenticate.then(() => undefined, () => undefined);
      if (!await authenticate) return;
      assertSession(generation);
      setReady(true);
    } catch (reason) {
      report(reason);
    } finally {
      if (generation === sessionGeneration) {
        bridge()?.ready?.();
        setLoading(false);
      }
    }
  }
  useEffect(() => {
    void bootstrap();
  }, []);
  useEffect(() => {
    function back(event: PopStateEvent) {
      setDetail(undefined);
      setSummary(false);
      setSelected(undefined);
      setPhoto(undefined);
      setCancel(undefined);
      setRoute(
        tabs.find((tab) => tab.id === event.state?.route)?.id || initialRoute(),
      );
    }
    history.replaceState({ route }, "");
    window.addEventListener("popstate", back);
    return () => window.removeEventListener("popstate", back);
  }, []);
  useEffect(() => {
    if (route === "profile" && ready) void load();
    const reconnect = () => { void bootstrap(); };
    function refresh() {
      if (document.visibilityState === "hidden") return;
      if ((bridge()?.initData || "") !== launch.current) void bootstrap();
      else if (ready && !demo) {
        void api<{contact: Contact | null}>("/api/profile/contact")
          .then(({contact}) => setProfile(current => current && {...current, contact})).catch(report);
        if (route === "profile") void load();
      } else if (route === "profile" && ready) void load();
    }
    const timer = route === "profile" && ready ? window.setInterval(refresh, 15000) : undefined;
    window.addEventListener("focus", refresh);
    window.addEventListener("elenium-session-ended", reconnect);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", refresh);
      window.removeEventListener("elenium-session-ended", reconnect);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [route, ready, demo]);
  useEffect(() => {
    const back = bridge()?.BackButton;
    const action = () =>
      detail
        ? setDetail(undefined)
        : summary
          ? setSummary(false)
          : history.back();
    if (route !== "home" || detail || summary) {
      back?.show();
      back?.onClick(action);
    } else back?.hide();
    return () => back?.offClick(action);
  }, [route, detail, summary]);

  function go(next: Route) {
    setError("");
    setDetail(undefined);
    if (next === route) return;
    scroll.current[route] = window.scrollY;
    history.pushState({ route: next }, "", next === "home" ? "/" : "/" + next);
    setRoute(next);
    requestAnimationFrame(() => window.scrollTo(0, scroll.current[next] || 0));
  }
  function browse(id = "cuts") {
    setChoose(false);
    setCategory(id);
    setQuery("");
    go("services");
    requestAnimationFrame(() => window.scrollTo(0, 0));
  }
  function pick(item: Service) {
    setService(item);
    setEditing(undefined);
    setSummary(false);
    setSuccess(undefined);
    setSlot("");
    setFlexible(false);
    setChoose(false);
    go("booking");
    requestAnimationFrame(() => window.scrollTo(0, 0));
  }
  function edit(entry: Entry) {
    const item = catalog?.services.find((item) => item.id === entry.service_id);
    if (!item) return;
    pick(item);
    setEditing(entry);
    const previous = entry.requested_at?.slice(0, 10) || today();
    setDate(previous < today() ? today() : previous);
  }
  async function savePreferences(change: Partial<Preferences>) {
    if (pending.current) return;
    const generation = sessionGeneration;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      const updated = await api<Preferences>("/api/profile/preferences", "POST", change);
      setPreferences(updated);
      if (requestPermission && updated.contact) {
        setRequestPermission(false);
        if (route === "booking" && service) setSummary(true);
      }
      if (change.notifications === false) { setOff(false); await load(); }
    } catch (reason) { report(reason); }
    finally {
      if (generation === sessionGeneration) { pending.current = false; setBusy(false); }
    }
  }

  function beginSummary() {
    setError("");
    if (!demo && !editing && !preferences.contact) setRequestPermission(true);
    else setSummary(true);
  }

  function editPhone() {
    setError("");
    setPhone("");
    setProof(undefined);
    setManualPhone(false);
    setContactEdit(true);
  }

  async function submit() {
    if (!service || pending.current) return;
    setError("");
    setBusy(true);
    const generation = sessionGeneration;
    pending.current = true;
    const schedule = flexible
      ? { flexible: true }
      : { requested_date: date, requested_time: slot };
    try {
      let result: Entry;
      if (editing)
        result = await api("/api/bookings/" + editing.id, "PATCH", {...schedule, version: editing.version});
      else {
        const payload = {
          ...schedule,
          service_id: service.id,
          ...(!demo
            ? {
                contact_name: name,
                use_saved_contact: true,
                use_profile_preferences: true,
              }
            : {}),
        };
        const signature = JSON.stringify(payload);
        if (draft.current.signature !== signature)
          draft.current = { signature, key: crypto.randomUUID() };
        result = await api("/api/bookings", "POST", {
          ...payload,
          idempotency_key: draft.current.key,
        });
      }
      setSuccess(result);
      setSummary(false);
      setEditing(undefined);
      setName(profile?.display_name || "");
      setPhone("");
      setProof(undefined);
            draft.current = { key: crypto.randomUUID(), signature: "" };
      window.scrollTo(0, 0);
    } catch (reason) {
      report(reason);
    } finally {
      if (generation === sessionGeneration) {
        setBusy(false);
        pending.current = false;
      }
    }
  }
  async function cancelBooking() {
    if (!cancel || pending.current) return;
    setBusy(true);
    const generation = sessionGeneration;
    pending.current = true;
    try {
      await api("/api/bookings/" + cancel.id, "PATCH", { cancel: true, version: cancel.version });
      setCancel(undefined);
      setSelected(undefined);
      await load();
    } catch (reason) {
      report(reason);
    } finally {
      if (generation === sessionGeneration) {
        setBusy(false);
        pending.current = false;
      }
    }
  }
  async function respond(entry: Entry, action: "accept" | "request_other") {
    if (pending.current) return;
    const generation = sessionGeneration;
    pending.current = true;
    setBusy(true);
    try {
      const result = await api<Entry>("/api/bookings/" + entry.id, "PATCH", {action, version: entry.version});
      setSelected(undefined);
      await load();
      assertSession(generation);
      if (action === "request_other") edit(result);
    } catch (reason) { report(reason); if (generation === sessionGeneration) await load(); }
    finally {
      if (generation === sessionGeneration) { pending.current = false; setBusy(false); }
    }
  }

  async function requestPhone() {
    const generation = sessionGeneration;
    const max = bridge();
    if (!max?.requestContact || pending.current) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await max.requestContact();
      assertSession(generation);
      if (result?.error?.code?.endsWith("user_refused_provide_phone_number"))
        throw new Error("Вы отказались передать номер. Можно указать его вручную.");
      if (result?.error) throw new Error("MAX не смог запросить номер. Попробуйте через чат.");
      if (!result?.phone || typeof result.hash !== "string" || !result.authDate)
        throw new Error("MAX не вернул подтверждение номера. Попробуйте через чат.");
      const {contact} = await api<{contact: Contact | null}>("/api/profile/contact", "POST", {
        phone: "+" + String(result.phone).replace(/^\+/, ""),
        proof: {authDate: String(result.authDate), hash: result.hash},
      });
      setProfile(current => current && {...current, contact});
      setPhone("");
      setProof(undefined);
      setContactEdit(false);
    } catch (reason) {
      if (!(reason instanceof StaleSession)) { setManualPhone(true); report(reason); }
    } finally {
      if (generation === sessionGeneration) { pending.current = false; setBusy(false); }
    }
  }

  async function updateContact(remove = false) {
    if (pending.current) return;
    const generation = sessionGeneration;
    pending.current = true;
    setBusy(true);
    try {
      const {contact} = await api<{contact: Contact | null}>(
        remove ? "/api/profile/contact/remove" : "/api/profile/contact", "POST",
        remove ? {} : {phone, ...(proof ? {proof} : {})});
      setProfile((current) => current && {...current, contact});
      setContactEdit(false);
      setPhone("");
      setProof(undefined);
    } catch (reason) { report(reason); }
    finally {
      if (generation === sessionGeneration) { pending.current = false; setBusy(false); }
    }
  }

  function favorite(id: string) {
    if (!favoritesScope) return;
    const list = favorites.includes(id) ? favorites.filter((item) => item !== id) : [...favorites, id];
    setFavorites(list);
    try { localStorage.setItem("elenium-favorites:" + favoritesScope, JSON.stringify(list)); } catch {}
  }

  const active = (entry: Entry) => !["cancelled", "rejected"].includes(entry.status)
    && (!entry.requested_at || Date.parse(entry.requested_at) > Date.now());
  const entryCard = (entry: Entry) => (
    <button key={entry.id} className="entry panel" onClick={() => setSelected(entry)}>
      <span><strong>{entry.service_name}</strong><small>{dated(entry)}</small><small>{titles[entry.status]}</small></span>
      <ChevronRight size={18} />
    </button>
  );
  const phoneField = (
    <>
      {bridge()?.requestContact && <button disabled={busy} onClick={() => void requestPhone()}>Поделиться номером из MAX</button>}
      {!bridge()?.requestContact && <p>В этом клиенте MAX встроенный запрос номера недоступен.</p>}
      <a href={"https://max.ru/" + studio.bot_username} onClick={event => {
        if (bridge()?.openMaxLink) {
          event.preventDefault();
          bridge()?.openMaxLink?.("https://max.ru/" + studio.bot_username);
        }
      }}>Сохранить телефон через чат</a>
      <small>В чате выберите «Сохранить телефон для заявок», затем вернитесь в приложение.</small>
      {!manualPhone && bridge()?.requestContact && <button onClick={() => setManualPhone(true)}>Ввести номер вручную</button>}
      {(manualPhone || !bridge()?.requestContact) && <label className="field">Телефон
        <input type="tel" placeholder="+7…" value={phone} onChange={(event) => {
          setPhone(event.target.value); setProof(undefined);
        }} />
      </label>}
    </>
  );

  const prominentCuts = [
    "svc-001",
    "svc-002",
    "svc-003",
    ...(catalog?.services
      .filter(
        (item) => item.category_id === "cuts" && item.name.includes("чёлки"),
      )
      .map((item) => item.id) || []),
  ];
  const visibleServices = catalog?.services.filter((item) =>
    query
      ? item.name
          .toLocaleLowerCase("ru")
          .includes(query.toLocaleLowerCase("ru").trim())
      : item.category_id === category &&
        (category !== "cuts" || allCuts || prominentCuts.includes(item.id)),
  );
  const dated = (entry: Entry) =>
    entry.requested_at
      ? readable.format(new Date(entry.requested_at)) + " (Москва)"
      : "Подберём вместе";
  const description = (id: string) =>
    id === "cuts"
      ? "Современные формы и индивидуальный подход"
      : id === "complex"
        ? "AIR TOUCH · OMBRÉ · SHATUSH"
        : "Холодный ботокс";
  const modal = (heading: string, close: () => void, body: React.ReactNode) => (
    <div className="overlay" onClick={close}>
      <section
        className="sheet"
        role="dialog"
        aria-modal="true"
        aria-label={heading}
        onClick={(event) => event.stopPropagation()}
      >
        <button className="close" aria-label="Закрыть" onClick={close}>
          <X size={21} />
        </button>
        <h2>{heading}</h2>
        {body}
      </section>
    </div>
  );

  if (route === "admin") {
    return <div className="app">
      {ready && isAdmin ? <Admin api={api} bookingId={adminBooking} proposeOnOpen={launchTarget.startsWith("admin_")} demo={demo} horizon={demo ? 6 : horizon}
        services={catalog?.services || []} toClient={() => go("home")} /> :
        <main className="admin-page"><h1>Управление записями</h1>
          <p>{loading ? "Проверяем права…" : "Управление записями доступно администратору."}</p>
          <button onClick={() => go("home")}>В каталог</button>
        </main>}
    </div>;
  }
  return (
    <div className="app">
      <header className={route === "home" ? "brand home-brand" : "brand"}>
        {route !== "home" && !bridge()?.initData && (
          <button
            className="back"
            aria-label="Назад"
            onClick={() => history.back()}
          >
            <ArrowLeft size={22} />
          </button>
        )}
        <img src={logo} alt="ELENIUM Beauty Studio" />
      </header>
      <main>
        {loading && <p role="status">Загружаем ELENIUM…</p>}
        {error && (
          <div className="error" role="alert">
            {error}
            {!ready && (
              <button onClick={() => void bootstrap()}>Повторить</button>
            )}
          </div>
        )}
        {catalog && route === "home" && (
          <>
            <section className="hero">
              {pictures("photo-03") && (
                <img
                  className="hero-photo"
                  src={"/" + pictures("photo-03")!.path}
                  alt=""
                />
              )}
              <h1>
                Красота
                <br />в гармонии
                <br />с собой
              </h1>
              <div className="line" />
              <div className="hero-caption">
                <h2>{specialist.name}</h2>
                <p>
                  {specialist.title} · {specialist.experience}
                </p>
              </div>
            </section>
            <button
              className="primary"
              onClick={() => {
                browse();
                setChoose(true);
              }}
            >
              <CalendarDays />
              Записаться онлайн
              <ChevronRight />
            </button>
            <details className="promo">
              <summary>
                <strong>−{studio.promotion.percent}%</strong>
                <span>
                  на первое
                  <br />
                  посещение<small>{studio.promotion.description}</small>
                </span>
                <i aria-hidden="true" />
              </summary>
              <p>
                {studio.promotion.source_text}. Условия уточняются в студии.
              </p>
            </details>
            <div className="heading-row">
              <h2>Услуги студии</h2>
              <button onClick={() => browse()}>
                Все услуги <ChevronRight size={17} />
              </button>
            </div>
            <div className="tile-grid">
              {cards.map((card) => (
                <button
                  key={card.id}
                  className={card.id === "care" ? "tile care-visual" : "tile"}
                  onClick={() => browse(card.id)}
                  style={img(visual(card.id))}
                >
                  <span>{card.name}</span>
                </button>
              ))}
            </div>
            <div className="contact-strip">
              <MapPin />
              <span>{studio.contacts.address}</span>
              <Clock />
              <span>10:00–22:00</span>
            </div>
            <section className="below" id="about">
              <h2>О Елене</h2>
              <p>{specialist.bio}</p>
              <ul>
                {specialist.specializations.map((text) => (
                  <li key={text}>{text}</li>
                ))}
              </ul>
              <p>{specialist.education}</p>
              <div className="benefits">
                {studio.benefits.map((item) => (
                  <article className="panel" key={item.title}>
                    <h3>{item.title}</h3>
                    <p>{item.text}</p>
                  </article>
                ))}
              </div>
            </section>
            {Boolean(media?.photos.length) && (
              <section className="below">
                <h2>Наши работы</h2>
                <div className="gallery">
                  {media?.photos.map((item, index) => (
                    <button
                      key={item.id}
                      aria-label={"Открыть работу " + (index + 1)}
                      onClick={() => setPhoto(item)}
                    >
                      <img
                        loading="lazy"
                        src={"/" + item.path}
                        alt={"Работа " + (index + 1)}
                      />
                    </button>
                  ))}
                </div>
              </section>
            )}
            <section className="below" id="reviews">
              <h2>Отзывы</h2>
              {studio.reviews.map((item) => (
                <blockquote key={item.author}>
                  <h3>{item.author}</h3>
                  <p>{item.text}</p>
                </blockquote>
              ))}
            </section>
            <section className="below" id="contacts">
              <h2>Контакты</h2>
              <p>
                {studio.contacts.address} · {studio.contacts.hours_display}
              </p>
              <p>
                {studio.contacts.phone_display} · {studio.contacts.email}
              </p>
              {demo ? (
                <small>
                  В демонстрационном режиме связь со студией отключена.
                </small>
              ) : (
                <div className="actions">
                  <a href={"tel:" + studio.contacts.phone_e164}>Позвонить</a>
                  <a href={"mailto:" + studio.contacts.email}>Почта</a>
                  <a href={studio.contacts.telegram}>Telegram</a>
                  <a href={studio.contacts.vk}>ВКонтакте</a>
                </div>
              )}
              <p>
                <small>{catalog.price_disclaimer}</small>
              </p>
            </section>
          </>
        )}
        {catalog && route === "services" && (
          <>
            <h1>{choose ? "Выберите услугу" : "Услуги и цены"}</h1>
            <div className="tabs" aria-label="Категории услуг">
              {catalog.categories.map((item) => (
                <button
                  key={item.id}
                  className={category === item.id && !query ? "active" : ""}
                  onClick={() => {
                    setCategory(item.id);
                    setQuery("");
                  }}
                >
                  {item.name}
                </button>
              ))}
            </div>
            {!query && (
              <div
                className={category === "care" ? "banner care-visual" : "banner"}
                style={img(visual(category))}
              >
                <div>
                  <h2>
                    {
                      catalog.categories.find((item) => item.id === category)
                        ?.name
                    }
                  </h2>
                  {["cuts", "complex", "care"].includes(category) && (
                    <p>{description(category)}</p>
                  )}
                </div>
              </div>
            )}
            <div className="rows">
              {visibleServices?.map((item) => (
                <button key={item.id} onClick={() => setDetail(item)}>
                  <span>{item.name}</span>
                  <span>{item.display_price}</span>
                  <ChevronRight size={15} />
                </button>
              ))}
            </div>
            {query &&
              !catalog.services.some((item) =>
                item.name.toLowerCase().includes(query.toLowerCase().trim()),
              ) && <p>Ничего не найдено.</p>}
            {!query &&
              ["complex", "care"]
                .filter((id) => id !== category)
                .map((id) => (
                  <button
                    key={id}
                    className={id === "care" ? "banner shortcut care-visual" : "banner shortcut"}
                    onClick={() => {
                      setCategory(id);
                      window.scrollTo(0, 0);
                    }}
                    style={img(visual(id))}
                  >
                    <div>
                      <h2>
                        {
                          catalog.categories.find((item) => item.id === id)
                            ?.name
                        }
                      </h2>
                      <p>{description(id)}</p>
                      {id === "complex" && (
                        <small>Выход из чёрного · Блонд эксперт</small>
                      )}
                    </div>
                    {id === "complex" && (
                      <b>
                        от{" "}
                        {Math.min(
                          ...catalog.services
                            .filter(
                              (item) =>
                                item.category_id === id &&
                                item.price_status === "listed",
                            )
                            .map((item) => item.price_rub!),
                        ).toLocaleString("ru-RU")}{" "}
                        ₽
                      </b>
                    )}
                    <ChevronRight size={17} />
                  </button>
                ))}
            {!query && category === "cuts" && (
              <button
                className="more-cuts"
                onClick={() => setAllCuts(!allCuts)}
              >
                {allCuts ? "Свернуть стрижки" : "Показать все стрижки"}
              </button>
            )}
            <label className="search">
              <Search size={18} />
              <input
                placeholder="Найти услугу"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
              {query && (
                <button onClick={() => setQuery("")} aria-label="Очистить">
                  <X size={18} />
                </button>
              )}
            </label>
            <p className="caption">
              * +30% за длину и густоту для отмеченной услуги.{" "}
              {catalog.price_disclaimer}
            </p>
          </>
        )}
        {route === "booking" && !ready && !loading && <section className="panel">
          <h1>Запись на посещение</h1><p>Для записи откройте ELENIUM в MAX. Здесь можно посмотреть каталог.</p>
          <button onClick={() => browse()}>К услугам</button>
        </section>}
        {route === "booking" && ready && (
          <>
            <h1>{editing ? "Перенести заявку" : "Онлайн-запись"}</h1>
            {success ? (
              <section className="panel">
                <h2>{demo ? "Тестовая заявка создана" : "Заявка принята"}</h2>
                <p>
                  {success.service_name} · {dated(success)}
                </p>
                <p>{titles[success.status]}</p>
                <button className="primary" onClick={() => go("profile")}>
                  Мои заявки
                </button>
                <button
                  onClick={() => {
                    setSuccess(undefined);
                    go("home");
                  }}
                >
                  На главную
                </button>
              </section>
            ) : !service ? (
              <section className="panel">
                <h2>Выберите услугу</h2>
                <p>Укажите удобное время после выбора услуги.</p>
                <button
                  className="primary"
                  onClick={() => {
                    browse();
                    setChoose(true);
                  }}
                >
                  К услугам
                </button>
              </section>
            ) : (
              <>
                <button
                  className="booking-service"
                  onClick={() => setDetail(service)}
                >
                  <span
                    className="thumb"
                    style={img(visual(service.category_id))}
                  />
                  <span>
                    <strong>{service.name}</strong>
                    <b>{service.display_price}</b>
                    <small>
                      {service.note ||
                        service.duration_note ||
                        (service.category_id === "cuts"
                          ? "Умные стрижки, которые подчёркивают вашу индивидуальность"
                          : "Желаемое время согласовывает Елена.")}
                    </small>
                  </span>
                </button>
                <button
                  className="specialist panel"
                  onClick={() => {
                    go("home");
                    setTimeout(
                      () => document.getElementById("about")?.scrollIntoView(),
                      50,
                    );
                  }}
                >
                  <img src={logo} alt="" />
                  <span>
                    <strong>
                      {service.specialist_id
                        ? specialist.name
                        : "Специалист уточняется"}
                    </strong>
                    {service.specialist_id && (
                      <small>
                        {specialist.title}
                        <br />
                        {specialist.experience}
                      </small>
                    )}
                  </span>
                  <ChevronRight size={18} />
                </button>
                <h2>Желаемая дата и время</h2>
                <Windows api={api} url={`/api/availability?date=${date}&service_id=${service.id}${editing ? "&booking_id=" + editing.id : ""}`}
                  date={date} selectDate={value => {setDate(value); setSlot(""); setValidSlot(false); setFlexible(false);}}
                  horizon={horizon} value={slot} select={setSlot} onValid={setValidSlot} paused={flexible} />
                <div className="booking-foot">
                  <small>
                    {demo
                      ? "Демонстрационное расписание"
                      : "Время согласовывает Елена"}
                  </small>
                  <button
                    className={flexible ? "active" : ""}
                    onClick={() => setFlexible(!flexible)}
                  >
                    Подберём вместе
                  </button>
                </div>
                <button
                  className="primary"
                  disabled={!ready || (!flexible && !validSlot)}
                  onClick={beginSummary}
                >
                  <CalendarDays />
                  {editing ? "Проверить перенос" : "Отправить заявку"}
                  <ChevronRight />
                </button>
              </>
            )}
          </>
        )}
        {route === "profile" && (
          <>
            <h1>Профиль</h1>
            {ready && isAdmin && <button className="primary" onClick={() => go("admin")}>Управление записями</button>}
            <section className="panel profile">
              {profile?.avatar_url && profile.avatar_url !== failedAvatar
                ? <img className="profile-avatar" src={profile.avatar_url} alt="" referrerPolicy="no-referrer"
                    onError={() => setFailedAvatar(profile.avatar_url || "")} />
                : profile?.display_name ? <span className="profile-initials" aria-hidden="true">
                {profile.display_name.split(" ").slice(0, 2).map((part) => part[0]).join("")}
              </span> : <img src={logo} alt="" />}
              <div>
                <h2>{profile?.display_name || "Личный кабинет"}</h2>
                {profile && <small>Аккаунт MAX подключён</small>}
                {profile?.avatar_status === "not_provided" && <small className="profile-photo-status">MAX не передал фото профиля</small>}
                {(profile?.avatar_status === "blocked_source" || failedAvatar) &&
                  <small className="profile-photo-status">Фото MAX недоступно</small>}
                {!ready && !loading && <small>Для записи откройте ELENIUM в MAX.</small>}
                {demo && ready && <small>Проверка записи без бронирования</small>}
              </div>
            </section>
            {profile && <section className="panel">
              <h3>Контактный телефон</h3>
              <p>{profile.contact ? profile.contact.masked + (profile.contact.verified
                ? " · подтверждён MAX" : " · указан вручную") : "Номер не добавлен"}</p>
              <button onClick={() => {setPhone(""); setProof(undefined); setManualPhone(false); setContactEdit(true);}}>
                {profile.contact ? "Изменить номер" : "Добавить номер"}
              </button>
            </section>}
            {ready && <>
              <div className="heading-row">
                <h2>Предстоящие визиты</h2>
                <button onClick={() => void load()}>Обновить</button>
              </div>
              {entries.filter(active).map(entryCard)}
              {!entries.some(active) && <section className="panel">
                <h3>У вас пока нет предстоящих записей</h3>
                <button className="primary" onClick={() => browse()}>Выбрать услугу</button>
              </section>}
              <section className="below"><h2>История записей</h2>
                {entries.filter((entry) => !active(entry)).map(entryCard)}
                {entries.every(active) && <p>Пока нет записей в истории.</p>}
              </section>
            </>}
            {favorites.length > 0 && <section className="below"><h2>Избранное</h2>
              <div className="rows">{catalog?.services.filter((item) => favorites.includes(item.id)).map((item) => (
                <button key={item.id} onClick={() => setDetail(item)}><span>{item.name}</span><span>{item.display_price}</span><ChevronRight size={15}/></button>
              ))}</div>
            </section>}
            <section className="profile-links">
              {[
                { id: "about", name: "О студии" },
                { id: "reviews", name: "Отзывы" },
                { id: "contacts", name: "Контакты" },
              ].map((item) => (
                <button
                  key={item.id}
                  onClick={() => {
                    go("home");
                    setTimeout(
                      () => document.getElementById(item.id)?.scrollIntoView(),
                      50,
                    );
                  }}
                >
                  {item.name}
                  <ChevronRight size={16} />
                </button>
              ))}
              <details>
                <summary>Правила и конфиденциальность</summary>
                <p>
                  Имя и телефон передаются Елене с вашего согласия для согласования визита.
                  Сохранённый контакт можно удалить в профиле.
                </p>
              </details>
              {ready && <h3>Настройки уведомлений</h3>}
              {ready && !demo && <>
                <p className="caption">{preferences.notifications ? "Уведомления в MAX включены" : "Уведомления в MAX выключены"}</p>
                <button disabled={busy} onClick={() => preferences.notifications ? setOff(true) :
                  void savePreferences({notifications: true})}>
                  {preferences.notifications ? "Отключить уведомления" : "Включить уведомления"}
                  <ChevronRight size={16} />
                </button>
                <button disabled={busy} onClick={() => preferences.contact ?
                  void savePreferences({contact: false}) : setRequestPermission(true)}>
                  {preferences.contact ? "Отозвать разрешение на передачу контакта" : "Разрешить передачу контакта Елене"}
                  <ChevronRight size={16} />
                </button>
              </>}
            </section>
          </>
        )}
      </main>
      <nav aria-label="Основная навигация">
        {tabs.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            aria-current={route === id ? "page" : undefined}
            onClick={() => go(id)}
          >
            <Icon size={23} strokeWidth={1.6} />
            {label}
          </button>
        ))}
      </nav>
      {detail &&
        modal(
          detail.name,
          () => setDetail(undefined),
          <>
            <p className="detail-price">{detail.display_price}</p>
            {favoritesScope && <button aria-pressed={favorites.includes(detail.id)} onClick={() => favorite(detail.id)}>
              {favorites.includes(detail.id) ? "Убрать из избранного" : "Добавить в избранное"}
            </button>}
            {visual(detail.category_id) && (
              <img
                className="detail-img"
                src={"/" + visual(detail.category_id)!.path}
                alt="Иллюстрация категории"
              />
            )}
            <p>{detail.note}</p>
            <p>{detail.duration_note}</p>
            <button className="primary" onClick={() => pick(detail)}>
              {detail.price_status === "listed"
                ? "Записаться"
                : "Уточнить услугу"}
            </button>
          </>,
        )}
      {contactEdit && modal("Контактный телефон", () => {if (!busy) {setPhone(""); setProof(undefined); setContactEdit(false);}}, <>
        <p>Добавьте номер для связи по вашим заявкам. Номер используется только для согласования визита.</p>
        {phoneField}
        {error && <p className="error">{error}</p>}
        <button className="primary" disabled={!phone || busy} onClick={() => void updateContact()}>Сохранить номер</button>
        {profile?.contact && <button disabled={busy} onClick={() => {
          if (window.confirm("Удалить сохранённый телефон и контактные данные из заявок?")) void updateContact(true);
        }}>Удалить контакт</button>}
      </>)}
      {requestPermission && modal("Контакт для записи", () => {if (!busy) setRequestPermission(false);}, <>
        <p>Разрешите передать ваше имя и телефон Елене Крупской, чтобы она могла согласовать визит. Разрешение сохранится для следующих заявок.</p>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary" disabled={busy} onClick={() => void savePreferences({contact: true})}>
          Разрешить передачу контакта
        </button>
        <button disabled={busy} onClick={() => setRequestPermission(false)}>Не сейчас</button>
      </>)}
      {summary && !contactEdit && service && modal(
        editing ? "Проверка переноса" : "Проверьте заявку",
        () => { if (!busy) setSummary(false); },
        <div className="booking-review">
          <div className="review-service"><strong>{service.name}</strong><span>{service.display_price}</span></div>
          <dl>
            <div><dt>Визит</dt><dd>{flexible ? "Время подберём вместе" :
              readable.format(new Date(date + "T" + slot + ":00+03:00")) + " (Москва)"}</dd></div>
            <div><dt>Мастер</dt><dd>{service.specialist_id ? specialist.name : "Мастер уточняется"}</dd></div>
          </dl>
          {!demo && !editing && <>
            <label className="field">Ваше имя
              <input autoComplete="name" value={name} onChange={event => setName(event.target.value)} maxLength={80} />
            </label>
            <div className="review-contact">
              <div><small>Телефон</small><strong>{profile?.contact?.masked || "Номер не добавлен"}</strong></div>
              <button onClick={editPhone}>{profile?.contact ? "Изменить" : "Добавить номер"}</button>
            </div>
          </>}
          <p>Елена подтвердит вашу запись. Информация о визите будет доступна в личном кабинете.</p>
          {demo && <small className="caption">Проверка записи без бронирования</small>}
          {error && <p className="error" role="alert">{error}</p>}
          <button className="primary" disabled={busy || (!demo && !editing && (!name.trim() || !profile?.contact))}
            onClick={() => void submit()}>
            {busy ? "Сохраняем…" : editing ? "Сохранить перенос" : "Отправить заявку"}
          </button>
        </div>,
      )}
      {selected &&
        modal(
          selected.service_name,
          () => setSelected(undefined),
          <>
            <p>
              {selected.price}
            </p>
            <p>{dated(selected)}</p>
            {selected.held_at && <p>Исходный визит сохранён: {readable.format(new Date(selected.held_at))} (Москва)</p>}
            <p>{titles[selected.status]}</p>
            <p className="caption">
              {selected.notifications === "unavailable"
                ? "Личные уведомления недоступны. Следите за статусом в профиле."
                : selected.notifications === "sent"
                  ? "MAX принял уведомление."
                  : "Статус доставки проверяется."}
            </p>
            {selected.status === "proposed" && active(selected) && <div className="actions">
              <button disabled={busy} onClick={() => void respond(selected, "accept")}>Подтвердить предложенное время</button>
              <button disabled={busy} onClick={() => void respond(selected, "request_other")}>Выбрать другое время</button>
            </div>}
            {active(selected) && (
                <div className="actions">
                  <button
                    onClick={() => {
                      edit(selected);
                      setSelected(undefined);
                    }}
                  >
                    Перенести
                  </button>
                  <button
                    onClick={() => {
                      setCancel(selected);
                      setSelected(undefined);
                    }}
                  >
                    Отменить заявку
                  </button>
                </div>
              )}
          </>,
        )}
      {cancel &&
        modal(
          "Отменить заявку?",
          () => {
            if (!busy) setCancel(undefined);
          },
          <>
            <p>Запланированное напоминание будет отменено.</p>
            <button
              className="primary"
              disabled={busy}
              onClick={() => void cancelBooking()}
            >
              Да, отменить
            </button>
          </>,
        )}
      {off && modal("Отключить уведомления?", () => setOff(false),
        <button className="primary" disabled={busy} onClick={() => void savePreferences({ notifications: false })}>
          Отключить
        </button>,
      )}
      {photo &&
        modal(
          "Работа студии",
          () => setPhoto(undefined),
          <img
            className="gallery-full"
            src={"/" + photo.path}
            alt="Работа студии"
          />,
        )}
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
