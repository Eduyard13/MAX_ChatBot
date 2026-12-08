import { expect, test } from "@playwright/test";
import { mkdirSync } from "node:fs";

for (const width of [320, 375, 390, 480]) {
  test(`mobile flow at ${width}px`, async ({ page }) => {
    const height = width === 375 ? 812 : 844;
    await page.setViewportSize({ width, height });
    await page.route("https://st.max.ru/**", (route) => route.abort());
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: "Красота в гармонии с собой" }),
    ).toBeVisible();
    const out = process.env.SCREENSHOT_DIR;
    if (out) mkdirSync(out, { recursive: true });
    async function capture(name: string) {
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(width);
      if (out)
        await page.screenshot({
          path: `${out}/${width}-${name}.png`,
          animations: "disabled",
        });
    }
    await capture("home");
    await page
      .getByRole("navigation")
      .getByRole("button", { name: "Услуги" })
      .click();
    await expect(
      page.getByRole("heading", { name: "Услуги и цены" }),
    ).toBeVisible();
    await capture("services");
    await page.getByRole("button", { name: /Стрижка женская/ }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "Записаться", exact: true })
      .click();
    const days = page.locator(".calendar-grid button:enabled");
    if ((await days.count()) < 2)
      await page.getByRole("button", { name: "Следующая неделя" }).click();
    await page.locator(".calendar-grid button:enabled").last().click();
    await page.getByRole("button", { name: "14:00", exact: true }).click();
    await capture("booking");
    await page.getByRole("button", { name: "Отправить заявку" }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.getByRole("dialog").getByRole("button", { name: "Отправить заявку" }).click();
    await expect(
      page.getByRole("heading", { name: "Тестовая заявка создана" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Мои заявки" }).click();
    await expect(page.getByText("Ожидает согласования")).toBeVisible();
    await capture("profile");
    await page.getByRole("button", { name: /Стрижка женская/ }).click();
    await page.getByRole("button", { name: "Перенести", exact: true }).click();
    await page.getByRole("button", { name: "Подберём вместе" }).click();
    await page.getByRole("button", { name: "Проверить перенос" }).click();
    await page.getByRole("button", { name: "Сохранить перенос" }).click();
    await page.getByRole("button", { name: "Мои заявки" }).click();
    await expect(page.getByText("Подберём вместе")).toBeVisible();
    await page.getByRole("button", { name: /Стрижка женская/ }).click();
    await page.getByRole("button", { name: "Отменить заявку" }).click();
    await page.getByRole("button", { name: "Да, отменить" }).click();
    await expect(page.getByText("Отменена")).toBeVisible();
  });
}
