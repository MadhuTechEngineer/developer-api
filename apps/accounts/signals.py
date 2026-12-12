from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.contrib.auth.models import User
from apps.billing.models import Wallet, Transaction

@receiver(post_save, sender=User)
def create_user_wallet(sender, instance, created, **kwargs):
    if created:
        with transaction.atomic():
            wallet = Wallet.objects.create(user=instance, balance=50)
            Transaction.objects.create(
                wallet=wallet,
                transaction_type=Transaction.TransactionType.CREDIT,
                credit_amount=50,
                balance_after_transaction=50,
                reference_id=f"trial_{instance.id}",
            )   
