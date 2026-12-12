from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.contrib.auth.models import User
from apps.billing.models import Wallet, Transaction

INITIAL_TRIAL_CREDITS = 50

@receiver(post_save, sender=User)
def create_user_wallet(sender, instance, created, **kwargs):
    if created:
        with transaction.atomic():
            wallet = Wallet.objects.create(user=instance, balance=INITIAL_TRIAL_CREDITS)
            Transaction.objects.create(
                wallet=wallet,
                transaction_type=Transaction.TransactionType.CREDIT,
                credit_amount=INITIAL_TRIAL_CREDITS,
                balance_after_transaction=INITIAL_TRIAL_CREDITS,
                reference_id=f"trial_{instance.id}",
            )   
