import { createHmac } from "node:crypto";
import { mkdirSync } from "node:fs";
import { expect, test } from "@playwright/test";

const url = process.env.V15_LIVE_URL;

for (const width of [320, 375, 390, 480, 1280]) {
  test(`verified MAX profile and proposal at ${width}px`, async ({ page }) => {
    test.skip(!url, "Requires the isolated V1.5 visual fixture");
    const id = 42;
    const fields = {
      auth_date: String(Math.floor(Date.now() / 1000)),
      start_param: "profile",
      query_id: `fixture-${width}`,
      user: JSON.stringify({ id, first_name: "Анна", last_name: "Проверочная" }),
    };
    const signed = Object.entries(fields).sort().map(([key, value]) => `${key}=${value}`).join("\n");
    const key = createHmac("sha256", "WebAppData").update("local-visual-fixture").digest();
    const hash = createHmac("sha256", key).update(signed).digest("hex");
    const raw = new URLSearchParams({ ...fields, hash }).toString();

    await page.route("https://st.max.ru/**", (route) => route.abort());
    await page.addInitScript((initData) => {
      Object.assign(window, {
        WebApp: {
          initData,
          requestContact: async () => ({ error: { code: "user_refused_provide_phone_number" } }),
        },
      });
    }, raw);
    await page.setViewportSize({ width, height: width === 375 ? 812 : 844 });
    await page.goto(url + "/profile");
    await expect(page.getByRole("heading", { name: "Анна Проверочная" })).toBeVisible();
    await expect(page.getByText("Аккаунт MAX подключён")).toBeVisible();
    await expect(page.getByText("••• 0001", { exact: false })).toBeVisible();
    await expect(page.getByText(/демо|синтетич|тестов|гость/i)).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    const out = process.env.SCREENSHOT_DIR;
    async function capture(name: string) {
      if (!out) return;
      mkdirSync(out, { recursive: true });
      await page.screenshot({path: `${out}/${width}-live-${name}.png`, animations: "disabled"});
    }
    await capture("profile");
    await page.getByRole("button", { name: /Стрижка женская/ }).click();
    await expect(page.getByRole("button", { name: "Подтвердить предложенное время" })).toBeVisible();
    await capture("proposal");
    await page.getByRole("button", { name: "Закрыть" }).click();
    await page.getByRole("button", { name: "Изменить номер" }).click();
    await page.getByRole("button", { name: "Поделиться номером из MAX" }).click();
    await expect(page.getByRole("textbox", { name: "Телефон" })).toBeVisible();
    await capture("contact");
  });
}
