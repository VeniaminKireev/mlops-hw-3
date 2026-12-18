# MLOps. ДЗ 3

Я сделал чат поддержки NimbusDesk

В [agent.py](app/agent.py) граф из трёх шагов на выбор - там можно проверить аккаунт, найти инструкцию 
или поработать с заявкой

## Запуск

Нужны Docker Compose v2, make, bash, curl и Python 3.10+. При первом запуске скачается около 
620 МБ моделей. Всё работает на CPU. Пароль БД и токены создаются в `.env`

```bash
make up
make seed
make health
make test
```

В [health](http://localhost:8000/health) должно быть 23 фрагмента, domain и llm равны true. 
По умолчанию работает baseline. Для второй версии есть `make up CONFIG=candidate`

## Проверка

```bash
cli() { docker compose exec -T agent python -m app.smoke "$@"; }
cli chat a 'Можно загрузить файл 800 МиБ на Team?'
cli chat a 'Есть ли сбой загрузки?'
cli remember os 'Инструкции для Linux'
cli chat b 'Для какой ОС я просил инструкции?'
cli chat c 'Подготовь обращение про вход'
```

У Team лимит 1024 МиБ. По загрузке есть инцидент INC-17. В новом диалоге агент вспомнит Linux. 
Из черновика скопируй pid и подставь в следующую команду

```bash
PID=сюда_вставить_pid
cli confirm "$PID"
cli confirm "$PID"
docker compose exec -T -e AS_USER=boris agent python -m app.smoke chat x 'Покажи T100'
cli traces
```

Номер заявки должен совпасть при обоих подтверждениях. Борис не увидит T100. Потерю ответа после 
записи и смену версии документа проверяет `make test`

## Замеры

[Отчёт](reports/REPORT.md) и [трассы](reports/traces.html) уже лежат в reports. Повторный запуск п
ерезапишет результаты

```bash
make eval CONFIG=baseline
make eval CONFIG=candidate
for n in 1 4 8; do make load CONFIG=candidate CONCURRENCY=$n; done
make rollback
make summary
```

`make down` остановит сервисы. `make clean` заодно удалит БД с диалогами, памятью, заявками и 
индексом
