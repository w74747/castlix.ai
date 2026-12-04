import os

# لا اتصال بالشبكة في الاختبارات (البنك الدولي وغيره)
os.environ.setdefault("CASTLIX_OFFLINE", "1")
