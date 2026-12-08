import { createHmac } from "node:crypto";
import { mkdirSync } from "node:fs";
import { expect, test } from "@playwright/test";

const base = process.env.V15_LIVE_URL;
const tomorrow = () => new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Europe/Moscow", year: "numeric", month: "2-digit", day: "2-digit",
}).format(new Date(Date.now() + 86400000));

function signed(uid: number, tag: string) {
  const values = {
    auth_date: String(Math.floor(Date.now() / 1000)), query_id: tag + Date.now(),
    user: JSON.stringify({id: uid, first_name: uid === 310 ? "Елена" : "Анна", last_name: "Проверочная"}),
  };
  const key = createHmac("sha256", "WebAppData").update("local-visual-fixture").digest();
  const data = Object.entries(values).sort().map(([name,value]) => `${name}=${value}`).join("\n");
  return new URLSearchParams({...values, hash: createHmac("sha256", key).update(data).digest("hex")}).toString();
}

test("live client selects time in the shared calendar", async ({page}) => {
  test.skip(!base, "Requires the isolated live fixture");
  await page.setViewportSize({width: 390, height: 844});
  await page.route("https://st.max.ru/**", route => route.abort());
  await page.addInitScript(initData => Object.assign(window, {WebApp: {initData}}), signed(42, "windows"));
  await page.goto(base! + "/services");
  await page.getByRole("button", {name: /Стрижка женская/}).first().click();
  await page.getByRole("dialog").getByRole("button", {name: "Записаться", exact: true}).click();
  await expect(page.locator("input[type=time]")).toHaveCount(0);
  const day = tomorrow();
  if (!await page.getByRole("button", {name: day, exact: true}).count())
    await page.getByRole("button", {name: "Следующая неделя"}).click();
  await page.getByRole("button", {name: day, exact: true}).click();
  await page.getByRole("button", {name: "14:00", exact: true}).click();
  await expect(page.getByRole("button", {name: "14:00", exact: true})).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", {name: "Отправить заявку"})).toBeEnabled();
  const out = process.env.SCREENSHOT_DIR;
  if (out) {
    mkdirSync(out, {recursive: true});
    await page.screenshot({path: `${out}/02-client-calendar.png`, fullPage: true});
  }
  await page.getByRole("button", {name: "Отправить заявку", exact: true}).click();
  const review = page.getByRole("dialog", {name: "Проверьте заявку"});
  await expect(review).toBeVisible();
  await expect(review.getByRole("checkbox")).toHaveCount(0);
  await expect(review.getByText("••• 0001")).toBeVisible();
  await expect(review.getByRole("textbox", {name: "Ваше имя"})).toHaveValue("Анна Проверочная");
  if (out) await page.screenshot({path: `${out}/01-booking-review.png`});
});

test("bound administrator opens the cabinet and submits a visual proposal", async ({page}) => {
  test.skip(!base, "Requires the isolated live fixture");
  await page.setViewportSize({width: 390, height: 844});
  await page.route("https://st.max.ru/**", route => route.abort());
  await page.addInitScript(initData => Object.assign(window, {WebApp: {initData}}), signed(310, "admin"));
  await page.goto(base!);
  await expect(page.getByRole("heading", {name: "Мои записи"})).toBeVisible();
  const out = process.env.SCREENSHOT_DIR;
  if (out) {
    mkdirSync(out, {recursive: true});
    await page.getByText("Стрижка мужская", {exact: true}).waitFor();
    await page.screenshot({path: `${out}/03-admin-dashboard.png`, fullPage: true});
    await page.getByText("Стрижка мужская", {exact: true}).scrollIntoViewIfNeeded();
    await page.screenshot({path: `${out}/04-admin-bookings.png`});
  }
  await page.getByRole("button", {name: /Стрижка мужская/}).click();
  if (out) await page.screenshot({path: `${out}/05-admin-client-card.png`, fullPage: true});
  await page.getByRole("spinbutton", {name: "Длительность визита, мин"}).fill("60");
  await page.getByRole("button", {name: "Предложить другое время"}).click();
  const day = tomorrow();
  const calendar = page.getByRole("region", {name: "Календарь по московскому времени"});
  if (!await calendar.getByRole("button", {name: day, exact: true}).count())
    await calendar.getByRole("button", {name: "Следующая неделя"}).click();
  await calendar.getByRole("button", {name: day, exact: true}).click();
  await page.getByRole("button", {name: "17:00", exact: true}).click();
  await expect(page.getByText(/Предложение: .*17:00/)).toBeVisible();
  if (out) await page.screenshot({path: `${out}/08-admin-proposal.png`, fullPage: true});
  await page.getByRole("button", {name: "Отправить предложение"}).click();
  await expect(page.locator(".admin-card").getByText(/Ожидает ответа/)).toBeVisible();
  await page.getByRole("button", {name: "Рабочий график"}).click();
  await expect(page.getByRole("heading", {name: "Рабочие часы"})).toBeVisible();
  if (out) await page.screenshot({path: `${out}/390-admin-schedule.png`, fullPage: true});
  await page.getByRole("button", {name: "Закрыть весь день"}).click();
  await expect(page.getByText(/Закрыто/)).toBeVisible();
});

test("administrator configures days and adds a manual booking without clearing drafts on refresh", async ({page, browser}) => {
  test.skip(!base, "Requires the isolated live fixture");
  await page.setViewportSize({width: 375, height: 812});
  await page.route("https://st.max.ru/**", route => route.abort());
  await page.addInitScript(initData => Object.assign(window, {WebApp: {initData}}), signed(310, "manual"));
  await page.goto(base!);
  await page.getByRole("button", {name: "Рабочий график"}).click();
  await expect(page.getByRole("heading", {name: "Рабочие часы"})).toBeVisible();
  await page.getByRole("button", {name: "Ср", exact: true}).click();
  await page.getByRole("button", {name: "Чт", exact: true}).click();
  await page.getByRole("button", {name: "Применить к выбранным дням"}).click();
  const out = process.env.SCREENSHOT_DIR;
  if (out) await page.screenshot({path: `${out}/06-schedule-setup.png`, fullPage: true});
  await page.getByRole("button", {name: "Сохранить график"}).click();
  await expect(page.getByRole("button", {name: "Сохранить график"})).toBeEnabled();
  await page.getByRole("button", {name: "Заявки и визиты"}).click();
  await page.getByRole("button", {name: "Добавить запись"}).click();
  const form = page.getByRole("region", {name: "Ручная запись"});
  await form.getByRole("textbox", {name: "Имя клиента"}).fill("Запись по телефону");
  await form.getByRole("textbox", {name: "Телефон, если есть"}).fill("+79990000005");
  await form.getByRole("combobox", {name: "Услуга"}).selectOption("svc-001");
  await form.getByRole("spinbutton", {name: "Стоимость, ₽"}).fill("4200");
  await form.getByRole("textbox", {name: "Комментарий для себя"}).fill("Синтетический сценарий");
  const day = tomorrow();
  const calendar = form.getByRole("region", {name: "Календарь по московскому времени"});
  if (!await calendar.getByRole("button", {name: day, exact: true}).count())
    await calendar.getByRole("button", {name: "Следующая неделя"}).click();
  await calendar.getByRole("button", {name: day, exact: true}).click();
  await form.getByRole("button", {name: "18:00", exact: true}).click();

  const customer = await browser.newContext();
  try {
    const auth = await customer.request.post(base! + "/api/auth/max", {
      headers: {Origin: base!}, data: {init_data: signed(42, "refresh-client")},
    });
    expect(auth.ok()).toBeTruthy();
    const {access} = await auth.json();
    const booked = await customer.request.post(base! + "/api/bookings", {
      headers: {Origin: base!, "X-Elenium-Session": access},
      data: {service_id: "svc-002", flexible: true, use_profile_preferences: true, use_saved_contact: true,
        idempotency_key: "fixture-refresh-booking-" + Date.now(), contact_name: "Проверка обновления"},
    });
    expect(booked.ok()).toBeTruthy();
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await expect(page.getByText(/Проверка обновления · Новая/)).toBeVisible();
    await expect(form.getByRole("textbox", {name: "Имя клиента"})).toHaveValue("Запись по телефону");
    await expect(form.getByRole("button", {name: "18:00", exact: true})).toHaveAttribute("aria-pressed", "true");
  } finally { await customer.close(); }
  if (out) await page.screenshot({path: `${out}/07-manual-booking.png`, fullPage: true});
  await form.getByRole("button", {name: "Сохранить запись"}).click();
  await expect(page.locator(".admin-card").getByText("Ручная запись")).toBeVisible();
  await expect(page.locator(".admin-card").getByText(/4 200 ₽ · Подтверждена/)).toBeVisible();
});
