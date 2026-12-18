"""Local MQTT broker for development and acceptance."""
import asyncio
from amqtt.broker import Broker

def local_broker(port=1883):
    return Broker({'listeners': {'default': {'type':'tcp','bind':f'127.0.0.1:{port}'}},
                     'plugins': {'amqtt.plugins.authentication.AnonymousAuthPlugin': {'allow_anonymous':True}}})
async def main():
    broker = local_broker()
    await broker.start()
    try:
        await asyncio.Event().wait()
    finally:
        await broker.shutdown()

if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
