"""Run with Python 3.11+, no third-party packages required."""
import argparse
import json
import logging
from pathlib import Path
from brain import Brain, NOTICE
from brain import local_reply
from conversation import ConversationMemory
from config import ConfigError, ROOT, Settings
from knowledge import Knowledge, read_limited, rows
from transport import APIError
from runtime import APP_VERSION, running_instance
from vk import Bot, VK


def evaluate(brain):
    """Only synthetic scenarios from the supplied file; never reads real dialogs."""
    scenarios = []
    for row in rows(read_limited(ROOT / 'docs' / 'testovye-scenarii.md')):
        if len(row) == 4 and row[0].isdigit() and row[2]:
            scenarios.append(row)
    if not scenarios or len({r[0] for r in scenarios}) != len(scenarios) or any(not r[3] for r in scenarios):
        raise ConfigError('Проверьте таблицу сценариев, номера и ожидаемые ответы.')
    # Reports contain only the supplied fictional test questions and fact-based replies.
    report = []
    for number, title, question, expected in scenarios:
        print(f'Сценарий {number}/{len(scenarios)}')
        report.append({'number': number, 'scenario': title, 'question': question,
                       'expected': expected, 'actual': brain.answer(question),
                       'result': 'Требуется ручная проверка'})
    dest = ROOT / 'reports'
    dest.mkdir(exist_ok=True)
    path = dest / 'scenarios_live.json'
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print('Фактические ответы сохранены в reports/scenarios_live.json. Сравните с expected.')


def diagnose_vk(settings):
    """One connection check; no model calls, event handling or messages.send."""
    vk = VK(settings)
    print('Проверка VK API и Long Poll. Ключи и адрес с ключом не выводятся.')
    print('Проверка сертификатов:', vk.http.tls_backend)
    if vk.http.tls_backend == 'Python/OpenSSL':
        print('Для системной проверки сертификатов установите зависимости из requirements.txt.')
    server = vk.server()
    print('VK API: сервер Long Poll получен.')
    result = vk.poll(server)
    failure = result.get('failed')
    if failure is not None:
        if type(failure) is int and failure in (1, 2, 3):
            print(f'Long Poll: получен служебный ответ failed={failure}; рабочий бот обрабатывает его автоматически.')
            return
        raise APIError('VK Long Poll', reason='неожиданный служебный ответ')
    if not isinstance(result.get('updates'), list) or not str(result.get('ts', '')).isdigit():
        raise APIError('VK Long Poll', reason='в ответе отсутствуют корректные updates или ts')
    print('Long Poll: соединение исправно. События не обрабатывались, сообщения не отправлялись.')


def main():
    parser = argparse.ArgumentParser(description='Учебный бот ВК «Практика Пикселя»')
    parser.add_argument('command', choices=['check', 'run', 'chat', 'evaluate', 'diagnose'])
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
    try:
        settings = Settings.read(require_openai=args.command in ('run', 'chat', 'evaluate'),
                                 require_vk=args.command in ('run', 'diagnose'))
        if args.command == 'diagnose':
            diagnose_vk(settings)
            return 0
        kb = Knowledge.load(demo=settings.demo)
        if args.command == 'check':
            print('База, системный промпт и конфигурация корректны. Сеть и ключи не проверялись.')
            print('DEMO_MODE включён.' if settings.demo else 'DEMO_MODE выключен.')
            return 0
        brain = Brain(settings, kb)
        if args.command == 'evaluate':
            evaluate(brain)
        elif args.command == 'chat':
            print(NOTICE)
            memory = ConversationMemory()
            while True:
                question = input('Вы (/exit — выход): ')
                if question.strip().lower() == '/exit':
                    break
                if question.strip().lower() == '/reset':
                    memory.clear('console')
                    print('Память диалога очищена. Напишите новый вопрос об обучении.')
                elif question.strip().lower() in ('/start', '/privacy'):
                    print(NOTICE)
                elif question.strip().startswith('/'):
                    print('Просто напишите вопрос об обучении. Для очистки памяти используйте /reset.')
                else:
                    direct = local_reply(question, kb)
                    answer = direct if direct is not None else brain.answer(question, history=memory.get('console'))
                    print(answer)
                    if direct is None and answer != kb.fallback():
                        memory.add('console', question, answer)
        else:
            with running_instance(ROOT / '.bot.lock'):
                logging.info('Версия %s. Папка: %s', APP_VERSION, ROOT)
                Bot(VK(settings), brain).run()
    except (ConfigError, APIError) as exc:
        print(str(exc))
        return 1
    except (KeyboardInterrupt, EOFError):
        print('\nБот остановлен.')
        return 0
    except Exception:
        # No traceback: network exceptions can contain query strings / LP credentials.
        logging.error('Непредвиденная ошибка. Бот остановлен; содержимое исключения скрыто.')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
