import { joinPaths } from "@remix-run/router";

import dayjs from "dayjs";
import "dayjs/locale/fa";
import "dayjs/locale/ru";
import "dayjs/locale/tr";
import "dayjs/locale/zh-cn";
import i18n from "i18next";
import LanguageDetector from "i18next-browser-languagedetector";
import HttpApi from "i18next-http-backend";
import { initReactI18next } from "react-i18next";
// English is compiled into the app: a missing / stale / cached language file can never show raw keys like "system.title".
// (src/locales/en.json is a copy of public/statics/locales/en.json, refreshed by `npm run build` through the prebuild step.)
import enBundle from "./en.json";

declare module "i18next" {
    interface CustomTypeOptions {
        returnNull: false;
    }
}

i18n
    .use(LanguageDetector)
    .use(initReactI18next)
    .use(HttpApi)
    .init(
        {
            debug: import.meta.env.NODE_ENV === "development",
            returnNull: false,
            fallbackLng: "en",
            resources: { en: { translation: enBundle } },
            partialBundledLanguages: true,
            interpolation: {
                escapeValue: false,
            },
            react: {
                useSuspense: false,
            },
            load: "languageOnly",
            detection: {
                caches: ["localStorage", "sessionStorage", "cookie"],
            },
            backend: {
                loadPath: joinPaths([
                    import.meta.env.BASE_URL,
                    `statics/locales/{{lng}}.json`,
                ]),
                queryStringParams: { v: __BUILD_ID__ },
            },
        },
        function (err, t) {
            dayjs.locale(i18n.language);
            document.documentElement.lang = i18n.language || "en";
        }
    );

i18n.on("languageChanged", (lng) => {
    dayjs.locale(lng);
    document.documentElement.lang = lng;      // CSS upper case depends on it (Turkish i -> İ)
});

export default i18n;
