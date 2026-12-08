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
    if (out && width === 390) await page.screenshot({path: `${out}/09-client-profile.png`});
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

test("avatar and favorites are scoped to the current verified MAX account", async ({ page }) => {
  test.skip(!url, "Requires the isolated V1.5 visual fixture");
  function launch(id: number, name: string, nonce: string, photo_url: string) {
    const fields = {
      auth_date: String(Math.floor(Date.now() / 1000)),
      query_id: nonce,
      user: JSON.stringify({ id, first_name: name, photo_url }),
    };
    const signed = Object.entries(fields).sort().map(([key, value]) => `${key}=${value}`).join("\n");
    const key = createHmac("sha256", "WebAppData").update("local-visual-fixture").digest();
    return new URLSearchParams({ ...fields, hash: createHmac("sha256", key).update(signed).digest("hex") }).toString();
  }
  const suffix = Date.now();
  const first = launch(42, "Анна", `a-${suffix}`, "https://cdn.max.ru/photo.png");
  const second = launch(43, "Вера", `b-${suffix}`, "https://cdn.max.ru/missing.png");
  const firstAgain = launch(42, "Анна", `a2-${suffix}`, "https://cdn.max.ru/photo.png");
  await page.route("https://st.max.ru/**", (route) => route.abort());
  await page.route("https://cdn.max.ru/missing.png", (route) => route.fulfill({ status: 404 }));
  await page.route("https://cdn.max.ru/photo.png", (route) => route.fulfill({
    contentType: "image/png",
    body: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aL5UAAAAASUVORK5CYII=", "base64"),
  }));
  await page.addInitScript((initData) => {
    Object.assign(window, { WebApp: { initData } });
    localStorage.setItem("elenium-favorites", '["svc-001"]');
  }, first);
  await page.goto(url + "/profile");
  await expect(page.getByRole("heading", { name: "Анна", exact: true })).toBeVisible();
  await expect.poll(() => page.locator(".profile-avatar").evaluate((image: HTMLImageElement) => image.naturalWidth)).toBe(1);
  await expect(page.getByRole("heading", { name: "Избранное" })).toHaveCount(0);

  await page.getByRole("button", { name: "Услуги", exact: true }).click();
  await page.getByRole("button", { name: /Стрижка женская/ }).first().click();
  await page.getByRole("button", { name: "Добавить в избранное" }).click();
  await page.getByRole("button", { name: "Закрыть" }).click();
  await page.getByRole("button", { name: "Профиль", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Избранное" })).toBeVisible();

  async function switchTo(initData: string) {
    await page.evaluate((data) => {
      Object.assign(window, { WebApp: { initData: data } });
      window.dispatchEvent(new Event("focus"));
    }, initData);
  }

  await switchTo(second);
  await expect(page.getByRole("heading", { name: "Вера", exact: true })).toBeVisible();
  await expect(page.locator(".profile-initials")).toHaveText("В");
  await expect(page.getByRole("heading", { name: "Избранное" })).toHaveCount(0);
  await expect(page.getByText("Предложено другое время")).toHaveCount(0);

  await switchTo(firstAgain);
  await expect(page.getByRole("heading", { name: "Анна", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Избранное" })).toBeVisible();
  await expect(page.getByText("Предложено другое время")).toBeVisible();
  const out = process.env.SCREENSHOT_DIR;
  if (out) {
    mkdirSync(out, { recursive: true });
    await page.screenshot({path: `${out}/account-favorites.png`});
  }
});
