"""Team Partner Agent: posting service only. Partner Ops has its own entrypoint."""
import os


def main():
    mode=os.environ.get('AGENT_RUNTIME_MODE','active')
    if mode=='standby':
        from standby import serve
        serve()
    elif mode=='active':
        from posting_service import run
        run()
    else:
        raise ValueError('AGENT_RUNTIME_MODE must be active or standby')


if __name__=='__main__':main()
