# Marzban + Hysteria 2 + Google Drive bot

Панель управления VPN на основе [Marzban 0.8.4](https://github.com/Gozargah/Marzban) со встроенным Hysteria 2 и Telegram-ботом,
который раздаёт подписки через Google Drive.

**Авторы:** xd ([@yone_xd](https://t.me/yone_xd)) и bugbusta ([@art_servers](https://t.me/art_servers)).
Основа — проект [Gozargah/Marzban](https://github.com/Gozargah/Marzban), лицензия [AGPL-3.0](LICENSE).

## Возможности

- Xray (VLESS, Trojan, Reality, XHTTP, Shadowsocks) и Hysteria 2 в одной панели и одной подписке
- Массовая настройка протоколов у пользователей, группы, лимит устройств
- Telegram-бот и ссылки на подписки через Google Drive
- Проверка состояния панели (`marzban doctor`) с понятными сообщениями в боте
- Обновление с пробным запуском и автоматическим возвратом к старой версии

## Установка

Нужен чистый или уже работающий с Marzban сервер Ubuntu/Debian, от 1 ГБ памяти, права root.

```bash
git clone --depth 1 https://github.com/bugbusta/marzban-hysteria2.git
cd marzban-hysteria2
sudo bash install.sh install
```

Первый администратор на новом сервере:

```bash
marzban cli admin create --sudo
```

Если на сервере уже есть Marzban, установщик сам сделает резервную копию и обновит его. После установки он сверяет с копией
пользователей, ключи и ссылки Google Drive; если чего-то не хватает или панель не запустилась, возвращается старая панель.
Проверено с базой SQLite; установку поверх MySQL/MariaDB сначала попробуйте на копии.

## Документация

- [Hysteria 2 и список изменений](README-HYSTERIA2.md) (на турецком)
- [Google API и бот](README-GOOGLE-API.md) (на турецком)
- [Happ](README-HAPP.md)
- [README исходного Marzban](README-marzban.md)
