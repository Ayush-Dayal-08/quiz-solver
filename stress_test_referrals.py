import logging
from server.user_db import UserDB
from server.app import check_referral_milestones, user_db, auth

logging.basicConfig(level=logging.INFO, format='%(message)s')

def run_referral_test():
    logging.info("🚀 Starting Referral System Stress Test")
    
    # 1. Create a Base User (The Referrer)
    referrer, is_new = user_db.create_or_get_user(
        email="referrer@amityonline.com",
        name="The Referrer",
        picture_url="",
        referred_by_code=None
    )
    
    logging.info(f"✅ Created Referrer! Referral Code: {referrer.referral_code}")
    
    # 2. Simulate 10 new users signing up using this referral code
    for i in range(1, 11):
        email = f"friend{i}@amityonline.com"
        _, is_new_friend = user_db.create_or_get_user(
            email=email,
            name=f"Friend {i}",
            picture_url="",
            referred_by_code=referrer.referral_code
        )
        if is_new_friend:
            logging.info(f"   -> Signed up {email}")
            # The API endpoint would call this:
            check_referral_milestones(referrer.email)
        
    # 3. Check Referrer's Stats
    stats = user_db.get_referral_stats(referrer.email)
    logging.info(f"\n📊 Referrer Stats after 10 signups: {stats}")
    
    # 4. Check generated keys in memory
    user_keys = [k for k in auth.api_keys.values() if k.owner_email == referrer.email]
    logging.info(f"\n🔑 Rewards generated for {referrer.email}:")
    for k in user_keys:
        logging.info(f"   -> {k.name} ({k.tier.value.upper()}): {k.key}")
        
    if len(user_keys) == 4:
        logging.info("\n✅ SUCCESS: 3 VIP Keys and 1 Private Key generated successfully!")
    else:
        logging.error(f"\n❌ FAILED: Expected 4 keys, found {len(user_keys)}")

if __name__ == "__main__":
    run_referral_test()
