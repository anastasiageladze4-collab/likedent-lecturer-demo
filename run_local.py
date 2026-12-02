"""Start Like Dent backend on this computer only, not a public network interface."""
import os
import uvicorn

from backend.envfile import load_env_file

if __name__=='__main__':
    load_env_file()  # e.g. LIKEDENT_DATABASE_URL for Supabase
    # Enable local-only test-doctor access on this machine. NEVER use in production.
    os.environ['LIKEDENT_LOCAL_DOCTOR_SELF_ACTIVATE']='1'
    os.environ['LIKEDENT_LOCAL_PASSWORD_RESET']='1'
    print('Like Dent LOCAL TEST: password reset and email verification codes appear in this Terminal. Do not use real records or expose to Internet.')
    uvicorn.run('backend.app:app',host='127.0.0.1',port=int(os.getenv('LIKEDENT_PORT','8765')),reload=False)
