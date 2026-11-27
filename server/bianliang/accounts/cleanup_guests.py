from bianliang.accounts.config import AccountSettings
from bianliang.accounts.purge import purge_inactive_guests
from bianliang.db import SessionLocal


if __name__ == '__main__':
    print(f'guests_removed={purge_inactive_guests(SessionLocal, AccountSettings().guest_retention_days)}')
