import dayjs from "dayjs";
import i18n from "i18next";

const part = (unit: "year" | "month" | "day" | "hour" | "minute", n: number) =>
  n === 0 ? [] : [i18n.t(`time.${unit}`, { count: Math.abs(n) }) as string];

export const relativeExpiryDate = (expiryDate: number | null | undefined) => {
  const dateInfo = { status: "", time: "" };
  if (expiryDate) {
    const target = dayjs(expiryDate * 1000);
    dateInfo.status = target.isAfter(dayjs()) ? "expires" : "expired";
    const d = dayjs.duration(target.diff(dayjs()));
    let slots = [...part("year", d.years()), ...part("month", d.months()), ...part("day", d.days())];
    if (slots.length === 0) slots = [...part("hour", d.hours()), ...part("minute", d.minutes())];
    if (slots.length === 0) slots = [i18n.t("time.lessThanMinute") as string];
    dateInfo.time = slots.join(", ");
  }
  return dateInfo;
};
