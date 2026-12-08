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
    await page.screenshot({path: `${out}/390-live-windows.png`});
  }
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
    await page.screenshot({path: `${out}/390-admin-bookings.png`, fullPage: true});
  }
  await page.getByRole("button", {name: /Стрижка мужская/}).click();
  await page.getByRole("spinbutton", {name: "Длительность визита, мин"}).fill("60");
  await page.getByRole("button", {name: "Предложить другое время"}).click();
  const day = tomorrow();
  const calendar = page.getByRole("region", {name: "Календарь по московскому времени"});
  if (!await calendar.getByRole("button", {name: day, exact: true}).count())
    await calendar.getByRole("button", {name: "Следующая неделя"}).click();
  await calendar.getByRole("button", {name: day, exact: true}).click();
  await page.getByRole("button", {name: "17:00", exact: true}).click();
  await expect(page.getByText(/Предложение: .*17:00/)).toBeVisible();
  if (out) await page.screenshot({path: `${out}/390-admin-proposal.png`, fullPage: true});
  await page.getByRole("button", {name: "Отправить предложение"}).click();
  await expect(page.locator(".admin-card").getByText(/Ожидает ответа/)).toBeVisible();
  await page.getByRole("button", {name: "Рабочий график"}).click();
  await expect(page.getByRole("heading", {name: "Рабочие часы"})).toBeVisible();
  if (out) await page.screenshot({path: `${out}/390-admin-schedule.png`, fullPage: true});
  await page.getByRole("button", {name: "Закрыть весь день"}).click();
  await expect(page.getByText(/Закрыто/)).toBeVisible();
});
