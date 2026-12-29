# ClinicOps: диспетчер расписания клиники (прототип)

Прогнозирует неявки, напоминает пациентам в MAX и заполняет отменённые окна из листа ожидания.

## Как это работает
1. Регистратура выгружает расписание из МИС в CSV (без ФИО, телефонов, диагнозов и услуг).
2. `train` учит модель на истории и проверяет её на более позднем периоде. Если модель не лучше
   среднего по клинике, она не используется.
3. Пациент подписывает согласие, получает одноразовую ссылку и подключает бота.
4. `worker` раз в минуту оценивает риск, шлёт напоминания (09:00–21:00) и предлагает окна.
5. Регистратор в панели видит риски и заявки «ВНЕСТИ В МИС». В МИС система сама не пишет.

## Быстрая проверка (Windows)
1. Установите Python 3.12 или новее с python.org, при установке отметьте «Add python.exe to PATH».
2. Распакуйте архив целиком (не запускайте из окна архива).
3. Двойной щелчок по `START_DEMO.bat`. Откроется страница с двумя «телефонами» пациентов.
4. `RUN_TESTS.bat` запускает тесты.

Linux/macOS: `./start_demo.sh`. Если порт 8000 занят, задайте переменную `PORT`.

## Проверить у себя (на вымышленных данных)
    python -m venv .venv && . .venv/bin/activate
    pip install -r requirements.txt pytest
    python -m pytest -q

## Демо панели (Linux/macOS)
    export $(python -m clinicops keys) CO_MAX_TOKEN=demo CO_BOT_NAME=demo CO_INSECURE_COOKIES=1
    python -m clinicops demo-data demo.csv
    python -m clinicops init
    python -m clinicops import demo.csv
    python -m clinicops train
    python -m clinicops add-user boss admin
    python -m clinicops serve            # http://127.0.0.1:8000

## Формат CSV
    appointment_id,patient_id,resource,starts_at,duration_min,booked_at,source,payment,status
    A1,P1,MRT-1,2027-01-20T14:00:00,30,2027-01-10T09:12:00,phone,cash,scheduled
source: phone|online|desk|referral|other; payment: cash|dms|oms|other;
status: scheduled|confirmed|cancelled|completed|noshow. Время без пояса считается местным.

## Боевой запуск
1. Сервер в России (у клиники или у российского хостера), диск зашифрован.
2. `.env` из `.env.example`; копию ключей хранить отдельно от копий базы.
3. Бот создаётся на platform MAX на юрлицо клиники; токен вписывается в `.env`.
4. Caddy (`Caddyfile`) даёт HTTPS. Панель открыта только с IP клиники.
5. Две службы (systemd) с `EnvironmentFile=.env`: `python -m clinicops serve` и `... worker`.
6. Подписать вебхук:
       curl -X POST https://platform-api2.max.ru/subscriptions \
         -H "Authorization: $CO_MAX_TOKEN" -H "Content-Type: application/json" \
         -d '{"url":"https://bot.example-clinic.ru/webhook","secret":"'$CO_WEBHOOK_SECRET'",
              "update_types":["bot_started","message_created","message_callback"]}'
7. Раз в неделю: `check-audit`, `train`, резервная копия.

## Что защищено и проверено тестами
Секрет вебхука, чужие записи и предложения, одноразовые ссылки, повторная доставка, гонки,
CSRF, XSS, инъекции, блокировка подбора пароля, заголовки безопасности, отказ от лишних
персональных данных при импорте, шифрование идентификаторов, отзыв согласия, удаление старых
данных, отсутствие секретов в логах приложения.

## Известные ограничения
- С настоящим MAX и настоящей МИС не проверялось: формат запросов сделан по dev.max.ru,
  в тестах MAX заменён имитацией. Ответ на нажатие кнопки приходит отдельным сообщением.
- Это не пентест и не аттестация по требованиям ФСТЭК; сертифицированных СЗИ и ГОСТ-шифрования нет.
- Журнал обнаруживает правку записей, но не отрезание его конца: копируйте его на другой сервер.
- Один аккаунт MAX = один пациент (родитель не подключит двоих детей).
- Блокировкой после 5 ошибок можно временно не пускать сотрудника, зная его логин.
- В панели нет двухфакторного входа; поэтому доступ ограничен по IP.
- Числовой ID пациента не должен содержать телефон, паспорт или фамилию латиницей.
