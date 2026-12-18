"""Read Telegram updates over the existing protected transport, deliver to local WSGI."""
import os
import sys
import time
import requests

sys.path.insert(0, '/opt/musculata/app')
import telegram_transport as transport

def emit(event):
    print(event, flush=True)

class Temporary(Exception):
    def __init__(self, delay=1):
        self.delay = delay

def call(method, **params):
    r = transport.post('https://api.telegram.org/bot' + os.environ['BOT_TOKEN'] + '/' + method,
                       json=params, timeout=(12, 38))
    if r.status_code == 429:
        raise Temporary(max(1, int(r.json().get('parameters', {}).get('retry_after', 10))))
    if r.status_code == 409:
        emit('conflict')
        raise Temporary(15)
    data = r.json()
    if r.status_code != 200 or not data.get('ok'):
        raise Temporary(4)
    return data['result']

def deliver(client, update):
    uid = update.get('update_id')
    if type(uid) is not int or uid < 0:
        raise Temporary(15)
    r = client.post('http://127.0.0.1:8000/telegram-webhook',
                    headers={'X-Telegram-Bot-Api-Secret-Token':os.environ['TELEGRAM_WEBHOOK_SECRET']},
                    json=update, timeout=(2, 45), allow_redirects=False)
    if r.status_code == 200:
        body = r.json()
        query = update.get('pre_checkout_query') or {}

        if body.get('method') == 'answerPreCheckoutQuery':
            if (
                not query.get('invoice_payload', '').startswith('testpay-')
                or not query.get('id')
                or body.get('pre_checkout_query_id') != query.get('id')
                or type(body.get('ok')) is not bool
            ):
                raise Temporary(5)

            params = {
                'pre_checkout_query_id': query['id'],
                'ok': body['ok']
            }
            if not body['ok']:
                params['error_message'] = 'Invalid test invoice'

            result = transport.post(
                'https://api.telegram.org/bot' + os.environ['BOT_TOKEN'] + '/answerPreCheckoutQuery',
                json=params, timeout=(3, 4)
            )
            data = result.json()

            if result.status_code == 200 and data.get('ok'):
                emit('payment_checkout_answered')
                return uid + 1

            if result.status_code == 400 and 'query is too old' in data.get('description', '').lower():
                emit('payment_checkout_expired')
                return uid + 1

            raise Temporary(1)

    if r.status_code != 200 or r.json().get('status') != 'ok':
        emit('handler_failed_' + str(r.status_code))
        raise Temporary(5)
    msg = update.get('message') or {}
    text = msg.get('text') or ''
    emit('start_handled' if text.split(' ',1)[0].split('@',1)[0] == '/start' else 'handled')
    return uid+1

def main():
    transport.configure()
    if sys.argv[1:] == ['test']:
        if not call('getMe')['is_bot']:
            raise SystemExit(4)
        info=call('getWebhookInfo')
        msg=info.get('last_error_message','').lower()
        reason=next((x for x in ('connection timed out','read timeout','timed out','timeout','reset','refused','handshake','ssl','401','500','502','503','404') if x in msg),'none' if not msg else 'other')
        print('CHECK pending='+str(info['pending_update_count'])+' webhook='+str(int(bool(info['url'])))+' error='+reason+' age='+str(int(time.time()-info.get('last_error_date',0))),flush=True)
        emit('api_ready')
        return
    if sys.argv[1:] == ['restore']:
        if not call('setWebhook', url='https://bot.mashinabodystore.ru/telegram-webhook',
                    secret_token=os.environ['TELEGRAM_WEBHOOK_SECRET'],max_connections=1,drop_pending_updates=False):
            raise SystemExit(4)
        emit('restored')
        return
    if sys.argv[1:] != ['receive']:
        raise SystemExit(2)
    client = requests.Session()
    client.trust_env=False
    offset = None
    initialized = False
    failures = 0
    ready = False
    while True:
        try:
            if not initialized:
                info=call('getWebhookInfo')
                if info['url']:
                    if info['url']!='https://bot.mashinabodystore.ru/telegram-webhook':
                        emit('unexpected_endpoint')
                        raise SystemExit(3)
                    if not call('deleteWebhook', drop_pending_updates=False):
                        raise Temporary()
                initialized=True
                emit('polling')
            params={'timeout':20,'limit':10}
            if offset is not None:
                params['offset']=offset
            batch=call('getUpdates',**params)
            if not ready:
                ready = True
                emit('connected')
            for update in batch:
                offset=deliver(client,update)
            failures=0
        except Exception as exc:
            failures=min(5,failures+1)
            emit('retry_'+type(exc).__name__)
            time.sleep(max(getattr(exc,'delay',0),min(20,2**failures)))

if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        emit('failure_'+type(exc).__name__)
        raise SystemExit(1) from None
