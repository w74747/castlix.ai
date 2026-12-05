import os

# لا اتصال بالشبكة في الاختبارات (البنك الدولي وغيره)
os.environ.setdefault("CASTLIX_OFFLINE", "1")
os.environ.setdefault("CASTLIX_NO_CACHE", "1")   # اختبارات التخزين المؤقت تفعّله بنفسها
