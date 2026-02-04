import os
import json
import requests
import urllib3
import time
from datetime import datetime, timedelta
import pymssql
from typing import Dict, List, Any, Optional, Tuple
from decimal import Decimal

# Отключение предупреждений SSL
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ==============================================
# КОНФИГУРАЦИЯ
# ==============================================

# Настройки прокси
PROXY_HOST = '192.168.1.2'
PROXY_PORT = 8080
PROXY_USER = 'kuzminiv'
PROXY_PASS = '12345678Q!'
PROXY_URL = f"http://{PROXY_USER}:{PROXY_PASS}@{PROXY_HOST}:{PROXY_PORT}"

# Настройки SQL Server
SQL_SERVER = '192.168.1.224'
SQL_PORT = 1433
SQL_DATABASE = None  # Определится автоматически
SQL_USERNAME = 'kuzmin'
SQL_PASSWORD = '76543210'

# Настройки API Инитпро-Касса согласно документации v2.1.2
INITPRO_API_BASE_URL_PRODUCTION = "https://kassa.initpro.ru/atl/api"
INITPRO_API_BASE_URL_TEST = "https://kassa-test.initpro.ru/atl/api"
INITPRO_API_BASE_URL = INITPRO_API_BASE_URL_PRODUCTION

# Версия API
API_VERSION = "v4"  # v4 для ФФД 1.05, v5 для ФФД 1.2

# Данные для авторизации
LOGIN = "zTaMfyB"
PASSWORD = "vH5Ay0awzkt2R8TP"
GROUP_CODE = "rji7156zeV"

# Данные компании
COMPANY_CONFIG = {
    "email": "mail@oblgaz.nnov.ru",
    "inn": "5262390050",
    "payment_address": "https://shop.oblgaznnov.ru",
}

# Путь для логов
OUTPUT_BASE_DIR = "/home/kuzminiv/cassaApiProg"
LOG_FILE = os.path.join(OUTPUT_BASE_DIR, "logs", "initpro_kassa.log")

# ==============================================
# КЛАСС ДЛЯ РАБОТЫ С API ИНИТПРО-КАССА
# ==============================================

class InitproKassaAPI:
    def __init__(self, login: str, password: str, group_code: str, api_version: str = "v4"):
        self.login = login
        self.password = password
        self.group_code = group_code
        self.api_version = api_version
        self.token = None
        self.token_expiry = None
        self.base_url = f"{INITPRO_API_BASE_URL}/{api_version}"
        self.sent_receipts = set()  # Храним sent external_ids
        
    def setup_proxy(self):
        """Настраиваем прокси для системы"""
        os.environ['HTTP_PROXY'] = PROXY_URL
        os.environ['HTTPS_PROXY'] = PROXY_URL
        os.environ['NO_PROXY'] = 'localhost,127.0.0.1'
        print(f"Настроен прокси: {PROXY_HOST}:{PROXY_PORT}")
        
    def get_auth_token(self, force_renew: bool = False, method: str = "GET") -> Optional[str]:
        """Получение авторизационного токена (два метода согласно документации)"""
        if not force_renew and self.token and self.token_expiry:
            if datetime.now() < self.token_expiry:
                return self.token
        
        if method.upper() == "GET":
            # Метод GET с параметрами в URL (стр. 10 документации)
            url = f"{self.base_url}/getToken?login={self.login}&pass={self.password}"
            headers = {}
            payload = None
        else:
            # Метод POST с JSON телом (стр. 9 документации)
            url = f"{self.base_url}/getToken"
            headers = {"Content-Type": "application/json; charset=utf-8"}
            payload = {"login": self.login, "pass": self.password}
        
        try:
            print(f"Попытка получения токена методом {method}...")
            print(f"URL: {url}")
            
            if method.upper() == "GET":
                response = requests.get(
                    url,
                    headers=headers,
                    proxies={"http": PROXY_URL, "https": PROXY_URL},
                    verify=False,
                    timeout=30
                )
            else:
                response = requests.post(
                    url,
                    json=payload,
                    headers=headers,
                    proxies={"http": PROXY_URL, "https": PROXY_URL},
                    verify=False,
                    timeout=30
                )
            
            print(f"Статус ответа: {response.status_code}")
            print(f"Ответ: {response.text[:200]}...")
            
            if response.status_code == 200:
                data = response.json()
                if data.get("error") is None:
                    self.token = data.get("token")
                    self.token_expiry = datetime.now() + timedelta(hours=24)
                    print(f"Токен получен успешно. Действует до: {self.token_expiry}")
                    print(f"Токен (первые 20 символов): {self.token[:20] if self.token else 'None'}...")
                    return self.token
                else:
                    error_text = data.get('error', {}).get('text', 'Неизвестная ошибка')
                    error_code = data.get('error', {}).get('code', '')
                    print(f"Ошибка получения токена (код {error_code}): {error_text}")
            else:
                print(f"Ошибка HTTP {response.status_code}: {response.text}")
                
        except Exception as e:
            print(f"Ошибка при получении токена: {e}")
            import traceback
            traceback.print_exc()
            
        return None
    
    def register_receipt(self, receipt_data: Dict, operation: str = "sell", 
                     wait_for_result: bool = True, timeout_seconds: int = 30) -> Tuple[bool, Dict]:
        """Регистрация чека в ККТ с опциональным ожиданием результата"""
        
        external_id = receipt_data.get('external_id')
        if external_id in self.sent_receipts:
            print(f"!!! Чек с external_id={external_id} уже отправлялся ранее!")
            return False, {"error": "Дублирование external_id"}

        print(f"\n{'='*50}")
        print(f"ОТПРАВКА ЧЕКА")
        print(f"{'='*50}")
        print(f"External ID: {external_id}")
        print(f"Операция: {operation}")
        print(f"Ожидание результата: {'ДА' if wait_for_result else 'НЕТ'}")
        if wait_for_result:
            print(f"Таймаут ожидания: {timeout_seconds} сек")
        print(f"{'='*50}")

        token = self.get_auth_token(method="GET")
        if not token:
            token = self.get_auth_token(method="POST")
        
        if not token:
            return False, {"error": "Не удалось получить токен авторизации"}
        
        valid_operations = ["sell", "sell_refund", "sell_correction", 
                            "buy", "buy_refund", "buy_correction",
                            "sell_refund_correction", "buy_refund_correction"]
        
        if operation not in valid_operations:
            return False, {"error": f"Недопустимая операция: {operation}"}
        
        url = f"{self.base_url}/{self.group_code}/{operation}"
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Token": token
        }
        
        try:
            print(f"URL: {url}")
            print(f"Group code: {self.group_code}")
            
            # Логируем основные данные чека
            receipt_sum = receipt_data.get('receipt', {}).get('total', 0)
            client_name = receipt_data.get('receipt', {}).get('client', {}).get('name', 'Не указано')
            print(f"Сумма: {receipt_sum} руб.")
            print(f"Клиент: {client_name}")
            
            start_time = time.time()
            response = requests.post(
                url,
                json=receipt_data,
                headers=headers,
                proxies={"http": PROXY_URL, "https": PROXY_URL},
                verify=False,
                timeout=60
            )
            
            request_time = time.time() - start_time
            print(f"Время запроса: {request_time:.2f} сек")
            
            result = response.json() if response.text else {}
            
            if response.status_code in [200, 201]:
                success = True
                if success:
                    self.sent_receipts.add(external_id)
                
                uuid = result.get('uuid')
                status = result.get('status')
                
                print(f"✓ Чек принят сервером")
                print(f"  UUID: {uuid}")
                print(f"  Статус: {status}")
                
                # Если запрошено ожидание результата и чек в статусе ожидания
                if wait_for_result and uuid and status == "wait":
                    print(f"\n⏳ Ожидание фискализации (макс. {timeout_seconds} секунд)...")
                    receipt_result = self.wait_for_receipt_processing(
                        uuid=uuid, 
                        timeout_seconds=timeout_seconds
                    )
                    
                    # Объединяем результаты
                    if receipt_result:
                        result.update(receipt_result)
                        print(f"\n✅ Фискализация завершена")
                
                return True, result
            else:
                print(f"✗ Ошибка регистрации чека")
                print(f"  Код HTTP: {response.status_code}")
                print(f"  Ответ: {result}")
                return False, result
                
        except requests.exceptions.Timeout:
            error_msg = f"Таймаут при отправке чека (60 секунд)"
            print(f"✗ {error_msg}")
            return False, {"error": error_msg}
            
        except requests.exceptions.ConnectionError:
            error_msg = f"Ошибка соединения с сервером"
            print(f"✗ {error_msg}")
            return False, {"error": error_msg}
            
        except Exception as e:
            print(f"✗ Ошибка при регистрации чека: {e}")
            import traceback
            traceback.print_exc()
            return False, {"error": str(e)}
    
    def wait_for_receipt_processing(self, uuid: str, timeout_seconds: int = 30, poll_interval: int = 2) -> Optional[Dict]:
        """
        Ожидание завершения обработки чека с периодическим опросом статуса
        """
        start_time = time.time()
        last_status = None
        poll_count = 0
        
        print(f"Начало ожидания фискализации...")
        print(f"UUID: {uuid}")
        print(f"Максимальное время ожидания: {timeout_seconds} секунд")
        print(f"Интервал опроса: {poll_interval} секунд")
        
        while time.time() - start_time < timeout_seconds:
            poll_count += 1
            success, status_result = self.get_receipt_status(uuid)
            
            if not success:
                error_msg = status_result.get('error', 'Неизвестная ошибка')
                print(f"❌ Ошибка при запросе статуса чека (попытка {poll_count}): {error_msg}")
                time.sleep(poll_interval)
                continue
            
            current_status = status_result.get('status')
            
            # Показываем прогресс только если статус изменился
            if current_status != last_status:
                if current_status == 'done':
                    print(f"✅ Фискализация завершена!")
                elif current_status == 'fail':
                    print(f"❌ Фискализация завершена с ошибкой")
                else:
                    print(f"⏳ Статус: {current_status}")
                last_status = current_status
            
            if current_status == 'done':
                elapsed = time.time() - start_time
                print(f"✅ Фискализация завершена за {elapsed:.1f} секунд")
                print(f"   Всего опросов: {poll_count}")
                
                payload = status_result.get('payload', {})
                
                # Извлекаем номер чека и другие фискальные данные
                receipt_info = {
                    'fiscal_receipt_number': payload.get('fiscal_receipt_number'),  # № чека в смене
                    'fiscal_document_number': payload.get('fiscal_document_number'),  # Номер ФД
                    'shift_number': payload.get('shift_number'),  # Номер смены
                    'receipt_date': payload.get('receipt_date'),  # Дата чека
                    'fn_number': payload.get('fn_number'),  # Номер ФН
                    'ecr_registration_number': payload.get('ecr_registration_number'),  # Рег. номер ККТ
                    'fiscal_document_attribute': payload.get('fiscal_document_attribute'),  # ФПД
                    'total': payload.get('total'),  # Сумма чека
                    'fns_site': payload.get('fns_site'),  # Сайт ФНС
                    'status': 'done'
                }
                
                print(f"\n📋 ФИСКАЛЬНЫЕ ДАННЫЕ:")
                print(f"   № чека в смене: {receipt_info['fiscal_receipt_number']}")
                print(f"   Номер ФД: {receipt_info['fiscal_document_number']}")
                print(f"   Смена: {receipt_info['shift_number']}")
                print(f"   Дата: {receipt_info['receipt_date']}")
                print(f"   ФПД: {receipt_info['fiscal_document_attribute']}")
                print(f"   Рег. номер ККТ: {receipt_info['ecr_registration_number']}")
                print(f"   Номер ФН: {receipt_info['fn_number']}")
                print(f"   Сумма: {receipt_info['total']} руб.")
                print(f"   Сайт ФНС: {receipt_info['fns_site']}")
                
                return {
                    'receipt_info': receipt_info,
                    'full_response': status_result,
                    'processing_time': elapsed,
                    'poll_count': poll_count
                }
            
            elif current_status == 'fail':
                elapsed = time.time() - start_time
                print(f"❌ Фискализация завершена с ошибкой за {elapsed:.1f} секунд")
                error_info = status_result.get('error', {})
                print(f"   Код ошибки: {error_info.get('code')}")
                print(f"   Текст ошибки: {error_info.get('text')}")
                return {
                    'receipt_info': {'status': 'fail', 'error': error_info},
                    'full_response': status_result,
                    'processing_time': elapsed,
                    'poll_count': poll_count
                }
            
            else:
                # Статус 'wait' или другой - продолжаем ожидание
                elapsed = time.time() - start_time
                if poll_count % 5 == 0:  # Показываем прогресс каждые 5 опросов
                    print(f"⏳ Ожидание... {elapsed:.0f}/{timeout_seconds} сек (опрос {poll_count})")
                time.sleep(poll_interval)
        
        print(f"⚠ Таймаут ожидания фискализации ({timeout_seconds} секунд)")
        print(f"   Всего опросов: {poll_count}")
        print(f"   Последний статус: {last_status}")
        return None
    
    def get_receipt_status(self, uuid: str) -> Tuple[bool, Dict]:
        """Получение статуса обработки чека"""
        token = self.get_auth_token()
        if not token:
            return False, {"error": "Не удалось получить токен авторизации"}
        
        url = f"{self.base_url}/{self.group_code}/report/{uuid}"
        headers = {"Token": token}
        
        try:
            response = requests.get(
                url,
                headers=headers,
                proxies={"http": PROXY_URL, "https": PROXY_URL},
                verify=False,
                timeout=30
            )
            
            if response.status_code == 200:
                result = response.json()
                return True, result
            else:
                return False, {"error": f"HTTP {response.status_code}: {response.text}"}
            
        except Exception as e:
            print(f"Ошибка при получении статуса чека: {e}")
            return False, {"error": str(e)}

# ==============================================
# КЛАСС ДЛЯ РАБОТЫ С БАЗОЙ ДАННЫХ
# ==============================================

class DatabaseManager:
    def __init__(self):
        self.connection = None
        self.database_name = None
        
    def setup_proxy(self):
        """Настраиваем прокси для системы"""
        os.environ['HTTP_PROXY'] = PROXY_URL
        os.environ['HTTPS_PROXY'] = PROXY_URL
        os.environ['NO_PROXY'] = 'localhost,127.0.0.1'
        
    def get_connection(self, database: str = None) -> Optional[pymssql.Connection]:
        """Устанавливаем соединение с SQL Server"""
        try:
            conn = pymssql.connect(
                server=SQL_SERVER,
                port=SQL_PORT,
                user=SQL_USERNAME,
                password=SQL_PASSWORD,
                database=database or (self.database_name if self.database_name else 'master'),
                as_dict=True
            )
            return conn
        except pymssql.Error as e:
            print(f"Ошибка подключения к SQL Server: {e}")
            return None
    
    def find_correct_database(self) -> Optional[str]:
        """Находим базу данных с таблицей io_check_export"""
        conn = self.get_connection('master')
        if not conn:
            return None
        
        try:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT name 
            FROM sys.databases 
            WHERE state = 0 AND name NOT IN ('master', 'model', 'msdb', 'tempdb')
            ORDER BY name
            """)
            
            databases = [row['name'] for row in cursor.fetchall()]
            
            for db_name in databases:
                print(f"Проверяем базу данных: {db_name}...")
                test_conn = self.get_connection(db_name)
                if not test_conn:
                    continue
                
                try:
                    cursor_test = test_conn.cursor()
                    # Проверяем наличие обеих таблиц
                    cursor_test.execute("""
                    SELECT TABLE_NAME 
                    FROM INFORMATION_SCHEMA.TABLES 
                    WHERE TABLE_NAME IN ('io_check_export', 'to_ao') 
                      AND TABLE_TYPE = 'BASE TABLE'
                    """)
                    
                    tables = cursor_test.fetchall()
                    table_names = [t['TABLE_NAME'] for t in tables]
                    
                    if 'io_check_export' in table_names:
                        print(f"✓ Найдена таблица io_check_export в БД: {db_name}")
                        self.database_name = db_name
                        
                        if 'to_ao' in table_names:
                            print(f"✓ Найдена таблица to_ao в БД: {db_name}")
                        else:
                            print(f"⚠ Таблица to_ao не найдена в БД: {db_name}")
                        
                        return db_name
                        
                except pymssql.Error:
                    continue
                finally:
                    test_conn.close()
                    
        except pymssql.Error as e:
            print(f"Ошибка поиска БД: {e}")
        finally:
            conn.close()
    
        print("!!! Таблица io_check_export не найдена ни в одной базе данных")
        return None
    
    def get_receipts_from_db(self, limit: int = None, receipt_id: int = None) -> List[Dict]:
        """Получаем чеки из таблицы io_check_export"""
        if not self.database_name:
            if not self.find_correct_database():
                print("Не найдена подходящая база данных")
                return []
        
        conn = self.get_connection()
        if not conn:
            return []
        
        try:
            cursor = conn.cursor()
            
            query = """
            SELECT 
                id,
                pay_id,
                name_cl,
                f_u,
                v_nds,
                bnds,
                snds,
                num_rs,
                num_doc,
                date_doc,
                date_pay,
                code1c,
                pack_id,
                rec_id,
                num_doc1c,
                email,
                advance
            FROM io_check_export
            WHERE 1=1
            """
            
            # Используем кортеж вместо списка
            if receipt_id:
                query += " AND id = %s"
                # Преобразуем в кортеж
                params = (receipt_id,)
            else:
                query += " ORDER BY id"
                params = ()  # Пустой кортеж
            
            if limit and not receipt_id:  # Если ищем по ID, лимит не нужен
                query += f" OFFSET 0 ROWS FETCH NEXT {limit} ROWS ONLY"
            
            print(f"Выполняем запрос: {query}")
            print(f"Параметры: {params}")
            cursor.execute(query, params)
            receipts = []
            
            for row in cursor.fetchall():
                receipt = {}
                for key, value in row.items():
                    if isinstance(value, Decimal):
                        receipt[key] = float(value)
                    elif isinstance(value, datetime):
                        receipt[key] = value.strftime("%Y-%m-%d %H:%M:%S")
                    else:
                        receipt[key] = value
                receipts.append(receipt)
            
            print(f"Получено записей: {len(receipts)}")
            return receipts
            
        except pymssql.Error as e:
            print(f"Ошибка выполнения запроса: {e}")
            return []
        finally:
            conn.close()

    def get_service_name_by_code(self, code1c: str) -> Optional[str]:
        """Получаем название услуги из таблицы to_ao по коду code1c"""
        if not self.database_name:
            return None
        
        conn = self.get_connection()
        if not conn:
            return None
        
        try:
            cursor = conn.cursor()
            
            # Ищем название услуги по коду code1c
            query = """
            SELECT name_gro 
            FROM to_ao 
            WHERE F1 = %s
            """
            
            cursor.execute(query, (code1c,))
            result = cursor.fetchone()
            
            if result and result.get('name_gro'):
                service_name = result['name_gro']
                print(f"Найдено название услуги для кода {code1c}: {service_name}")
                return service_name
            else:
                print(f"Название услуги для кода {code1c} не найдено в таблице to_ao")
                return None
                
        except pymssql.Error as e:
            print(f"Ошибка поиска услуги по коду {code1c}: {e}")
            return None
        finally:
            conn.close()

    def get_all_service_names(self) -> Dict[str, str]:
        """Получаем все названия услуг из таблицы to_ao"""
        if not self.database_name:
            return {}
        
        conn = self.get_connection()
        if not conn:
            return {}
        
        try:
            cursor = conn.cursor()
            
            query = """
            SELECT F1 as code, name_gro as service_name 
            FROM to_ao 
            WHERE name_gro IS NOT NULL AND name_gro != ''
            """
            
            cursor.execute(query)
            results = cursor.fetchall()
            
            service_dict = {}
            for row in results:
                code = str(row['code']).strip()
                service_name = str(row['service_name']).strip()
                if code and service_name:
                    service_dict[code] = service_name
            
            print(f"Загружено названий услуг: {len(service_dict)}")
            return service_dict
                
        except pymssql.Error as e:
            print(f"Ошибка получения списка услуг: {e}")
            return {}
        finally:
            conn.close()

# ==============================================
# ПРЕОБРАЗОВАТЕЛИ ДАННЫХ
# ==============================================

class ReceiptConverter:
    """Класс для преобразования данных из БД в формат API Инитпро-Касса"""
    
    def __init__(self, db_manager: DatabaseManager = None):
        self.db_manager = db_manager
        self.service_names_cache = {}
        
        if db_manager:
            self.load_service_names()

    def load_service_names(self):
        """Загружаем названия услуг из БД при инициализации"""
        if self.db_manager:
            print("Загрузка названий услуг из таблицы to_ao...")
            self.service_names_cache = self.db_manager.get_all_service_names()
            if self.service_names_cache:
                print(f"Загружено {len(self.service_names_cache)} названий услуг")
            else:
                print("Не удалось загрузить названия услуг")
    
    def get_service_name(self, code1c: str) -> str:
        """Получаем название услуги по коду code1c"""
        if not code1c:
            return None
        
        code_str = str(code1c).strip()
        
        # Проверяем кэш
        if code_str in self.service_names_cache:
            return self.service_names_cache[code_str]
        
        # Если не в кэше, пытаемся получить из БД
        if self.db_manager:
            service_name = self.db_manager.get_service_name_by_code(code_str)
            if service_name:
                self.service_names_cache[code_str] = service_name
                return service_name
        
        return None
    
    @staticmethod
    def get_payment_method_name(payment_method: str) -> str:
        """Получаем человекочитаемое название типа оплаты"""
        payment_names = {
            "advance": "АВАНС",
            "full_payment": "ПОЛНЫЙ РАСЧЕТ", 
            "partial_payment": "ЧАСТИЧНЫЙ РАСЧЕТ И КРЕДИТ",
            "full_prepayment": "ПОЛНАЯ ПРЕДОПЛАТА",
            "prepayment": "ЧАСТИЧНАЯ ПРЕДОПЛАТА",
            "credit": "КРЕДИТ",
            "credit_payment": "ОПЛАТА КРЕДИТА"
        }
        return payment_names.get(payment_method, "НЕИЗВЕСТНЫЙ ТИП")
    
    @staticmethod
    def should_skip_receipt(receipt_data: Dict) -> Tuple[bool, str]:
        """Проверяет, нужно ли пропустить чек"""
        advance_value = receipt_data.get('advance')
        
        if advance_value is None:
            return True, "Значение advance отсутствует"
            
        if not isinstance(advance_value, (int, float)):
            return True, f"Некорректный тип значения advance: {type(advance_value)}"
            
        return False, ""
    
    def convert_db_to_api_v4(self, receipt_data: Dict, operation: str = "sell") -> Dict:
        """
        Преобразует данные из таблицы io_check_export в формат для API Инитпро-Касса v4
        """
        # 1. Определение НДС (из БД)
        vat_percent = receipt_data.get("v_nds", 22)
        # ВАЖНОЕ ИЗМЕНЕНИЕ: НЕ берем сумму НДС из БД, а рассчитываем сами
        total_sum = float(receipt_data.get("snds", 0))  # Общая сумма чека
        
        # РАСЧЕТ СУММЫ НДС В КОДЕ
        if vat_percent == 0:
            vat_sum = 0.0
        else:
            # Формула: сумма НДС = общая сумма × (ставка НДС / (100 + ставка НДС))
            vat_sum = round(total_sum * (vat_percent / (100 + vat_percent)), 2)
        
        # Определение типа НДС для API
        if vat_percent in [20, 22]:  
            vat_type = "vat22"     
        elif vat_percent == 10:
            vat_type = "vat10"
        elif vat_percent == 0:
            vat_type = "vat0"
            vat_sum = 0.0
        elif vat_percent == 5:
            vat_type = "vat5"
        elif vat_percent == 7:
            vat_type = "vat7"
        else:
            vat_type = "none"
            vat_sum = 0.0
        
        # 2. Определение системы налогообложения (остается без изменений)
        f_u_value = str(receipt_data.get("f_u", "")).strip().lower()
        sno_type = "osn"  # По умолчанию
        
        if f_u_value == "ф" or f_u_value == "f" or f_u_value == "":
            sno_type = "osn"
        elif "упрощен" in f_u_value or "усн" in f_u_value:
            if "доход" in f_u_value and "расход" in f_u_value:
                sno_type = "usn_income_outcome"
            else:
                sno_type = "usn_income"
        elif "патент" in f_u_value:
            sno_type = "patent"
        elif "единый сельскохозяйственный" in f_u_value:
            sno_type = "esn"
        
        # 3. Внешний идентификатор (без изменений)
        pay_id = str(receipt_data.get('pay_id', '')).strip()
        if not pay_id:
            pay_id = str(receipt_data.get('id', ''))
        
        timestamp_suffix = datetime.now().strftime('%Y%m%d%H%M%S')
        external_id = f"{pay_id}_{timestamp_suffix}"[:128]
        
        # 4. Обработка даты (без изменений)
        timestamp = receipt_data.get('date_doc', datetime.now())
        
        if isinstance(timestamp, str):
            try:
                timestamp = timestamp.split('.')[0]
                for fmt in ["%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M:%S", "%Y-%m-%d"]:
                    try:
                        dt = datetime.strptime(timestamp, fmt)
                        if fmt == "%Y-%m-%d":
                            dt = dt.replace(hour=12, minute=0, second=0)
                        timestamp = dt.strftime("%d.%m.%Y %H:%M:%S")
                        break
                    except ValueError:
                        continue
                else:
                    timestamp = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
            except:
                timestamp = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        elif isinstance(timestamp, datetime):
            timestamp = timestamp.strftime("%d.%m.%Y %H:%M:%S")
        else:
            timestamp = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        
        # 5. Определение типа оплаты (без изменений)
        advance_value = receipt_data.get('advance')
        if advance_value == 1:
            payment_method = "advance"
        elif advance_value == 0:
            payment_method = "full_payment"
        elif advance_value == 2:
            payment_method = "partial_payment"
        elif advance_value == 3:
            payment_method = "credit_payment"
        else:
            payment_method = "full_payment"
        
        # 6. Определение предмета расчета (без изменений)
        if advance_value == 1:
            payment_object = "payment"  # Аванс/предоплата
        else:
            payment_object = "commodity"  # По умолчанию товар
        
        # 7. Данные клиента - ВАЖНОЕ ИЗМЕНЕНИЕ: убираем ФИО
        client_email = receipt_data.get("email", "").strip()
        if not client_email:
            client_email = "none"
        
        # Убираем имя клиента полностью
        client_name = ""  # Пустая строка вместо имени
        
        # 8. Определение названия товара/услуги
        code1c = receipt_data.get("code1c", "")
        item_name = None
        
        if code1c:
            service_name = self.get_service_name(code1c)
            if service_name:
                item_name = service_name
                print(f"✓ Найдено название услуги из to_ao: {item_name}")
        
        # Если название не найдено или нет code1c, используем fallback
        if not item_name:
            advance_value = receipt_data.get('advance')
            
            if advance_value == 1:
                item_name = "Авансовый платеж"
                print("ℹ Используется стандартное название для аванса")
            else:
                num_doc = receipt_data.get("num_doc", "")
                if num_doc:
                    item_name = f"Товар/услуга по документу {num_doc}"
                else:
                    item_name = "Товар/услуга"
                print("ℹ Используется fallback название")
        
        # 9. Финансовые данные (уже получили выше total_sum)
        price_per_unit = total_sum
        
        # 10. Добавляем информацию о сумме НДС в название позиции для наглядности
        # (Это делается только для вывода в консоль, в API данные передаются отдельно)
        vat_info_for_display = ""
        if vat_percent > 0:
            vat_info_for_display = f" (НДС {vat_percent}%: {vat_sum:.2f} руб.)"
        
        # 11. Формирование чека
        api_data = {
            "timestamp": timestamp,
            "external_id": external_id,
            "service": {
                "callback_url": ""
            },
            "receipt": {
                "client": {
                    "email": client_email,
                    "name": client_name[:256],
                },
                "company": {
                    "email": COMPANY_CONFIG["email"],
                    "sno": sno_type,
                    "inn": COMPANY_CONFIG["inn"],
                    "payment_address": COMPANY_CONFIG["payment_address"]
                },
                "items": [
                    {
                        "name": item_name[:128],
                        "price": price_per_unit,
                        "quantity": 1.0,
                        "sum": total_sum,
                        "measurement_unit": "шт.",
                        "payment_method": payment_method,
                        "payment_object": payment_object,
                        "vat": {
                            "type": vat_type,
                            "sum": vat_sum  # Рассчитанная сумма НДС
                        }
                    }
                ],
                "payments": [
                    {
                        "type": 1,
                        "sum": total_sum
                    }
                ],
                "total": total_sum
            }
        }
        
        # 12. Выводим информацию о НДС в консоль
        print(f"\n💰 РАСЧЕТ НДС:")
        print(f"   Общая сумма: {total_sum:.2f} руб.")
        print(f"   Ставка НДС: {vat_percent}%")
        print(f"   Сумма НДС: {vat_sum:.2f} руб.")
        print(f"   Сумма без НДС: {total_sum - vat_sum:.2f} руб.")
        
        # 13. Дополнительные поля (опционально)
        num_doc = receipt_data.get("num_doc", "")
        if num_doc:
            api_data["receipt"]["additional_user_props"] = {
                "name": "Номер документа",
                "value": str(num_doc)[:256]
            }
        
        # Сохраняем расчетные данные для вывода в лог
        api_data["_calculated_vat"] = {
            "percent": vat_percent,
            "amount": vat_sum,
            "total_without_vat": total_sum - vat_sum
        }
        
        return api_data
    
    @staticmethod
    def create_test_receipt_v4(payment_type: str = "full_payment") -> Dict:
        """Создает тестовый чек для проверки API v4"""
        current_time = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        
        return {
            "timestamp": current_time,
            "external_id": f"test_{int(time.time())}",
            "service": {
                "callback_url": ""
            },
            "receipt": {
                "client": {
                    "email": "test@example.com",
                    "name": "Тестовый Клиент"
                },
                "company": {
                    "email": COMPANY_CONFIG["email"],
                    "sno": "osn",
                    "inn": COMPANY_CONFIG["inn"],
                    "payment_address": COMPANY_CONFIG["payment_address"]
                },
                "items": [
                    {
                        "name": f"Тестовый товар ({payment_type})",
                        "price": 0.01,
                        "quantity": 1.0,
                        "sum": 0.01,    
                        "measurement_unit": "шт.",
                        "payment_method": payment_type,
                        "payment_object": "commodity",
                        "vat": {
                            "type": "vat22",
                            "sum": 0.00  
                        }
                    }
                ],
                "payments": [
                    {
                        "type": 1,
                        "sum": 0.01  
                    }
                ],
                "total": 0.01  
            }
        }

# ==============================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ==============================================

def setup_directories():
    """Создаем необходимые директории"""
    directories = [
        OUTPUT_BASE_DIR,
        os.path.join(OUTPUT_BASE_DIR, "logs"),
        os.path.join(OUTPUT_BASE_DIR, "data"),
        os.path.join(OUTPUT_BASE_DIR, "results")
    ]
    
    for directory in directories:
        if not os.path.exists(directory):
            os.makedirs(directory)
            print(f"Создана директория: {directory}")

def log_message(message: str):
    """Запись сообщений в лог-файл"""
    log_dir = os.path.dirname(LOG_FILE)
    if not os.path.exists(log_dir):
        os.makedirs(log_dir)
    
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log_entry = f"[{timestamp}] {message}\n"
    
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(log_entry)
    
    print(message)

def save_results(results: List[Dict]):
    """Сохранение результатов обработки"""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    results_dir = os.path.join(OUTPUT_BASE_DIR, "results")
    
    if not os.path.exists(results_dir):
        os.makedirs(results_dir)
    
    filename = os.path.join(results_dir, f"results_{timestamp}.json")
    
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2, default=str)
    
    print(f"\nРезультаты сохранены в: {filename}")
    
    successful = sum(1 for r in results if r.get("success") and not r.get("skipped"))
    failed = sum(1 for r in results if not r.get("success") and not r.get("skipped"))
    skipped = sum(1 for r in results if r.get("skipped"))
    
    print(f"\nСТАТИСТИКА:")
    print(f"    Всего записей: {len(results)}")
    print(f"    Успешно отправлено: {successful}")
    print(f"    С ошибками отправки: {failed}")
    print(f"    Пропущено: {skipped}")

# ==============================================
# ФУНКЦИИ ДЛЯ ТЕСТИРОВАНИЯ АУТЕНТИФИКАЦИИ
# ==============================================

def test_authentication_only():
    """Тестирование только аутентификации"""
    print("\n" + "="*60)
    print("ТЕСТИРОВАНИЕ АУТЕНТИФИКАЦИИ")
    print("="*60)
    
    # Сначала попробуем производственную среду
    global INITPRO_API_BASE_URL
    environments = [
        ("ПРОД", INITPRO_API_BASE_URL_PRODUCTION),
        ("ТЕСТ", INITPRO_API_BASE_URL_TEST)
    ]
    
    for env_name, env_url in environments:
        print(f"\n\n{'-'*60}")
        print(f"Тестирование в среде: {env_name}")
        print(f"URL: {env_url}")
        print('-'*60)
        
        INITPRO_API_BASE_URL = env_url
        
        api = InitproKassaAPI(
            login=LOGIN,
            password=PASSWORD,
            group_code=GROUP_CODE,
            api_version="v4"
        )
        api.setup_proxy()
        
        print(f"\n1. Попытка получения токена методом GET...")
        token_get = api.get_auth_token(method="GET")
        
        if not token_get:
            print(f"\n2. Попытка получения токена методом POST...")
            token_post = api.get_auth_token(method="POST")
        
        if token_get or token_post:
            print(f"\n✓ УСПЕШНО! Аутентификация прошла в среде {env_name}")
            return True
        else:
            print(f"\n✗ НЕ УДАЛОСЬ: Аутентификация не прошла в среде {env_name}")
    
    print("\n" + "="*60)
    print("РЕКОМЕНДАЦИИ:")
    print("="*60)
    print("1. Проверьте логин и пароль в личном кабинете Инитпро")
    print("2. Проверьте доступность сервера через прокси")
    print("3. Проверьте, что группа ККТ существует и активна")
    print("4. Попробуйте использовать тестовую среду (требуется доступ от техподдержки)")
    print("5. Проверьте настройки прокси и сетевую доступность")
    print("6. Свяжитесь с техподдержкой Инитпро для получения доступа к тестовой среде")
    print("\nДОПОЛНИТЕЛЬНЫЕ ПРОВЕРКИ:")
    print("- Попробуйте сделать запрос через curl или Postman напрямую")
    print("- Проверьте логи на стороне Инитпро (если есть доступ)")
    print("- Убедитесь, что учетная запись не заблокирована")
    
    return False

# ==============================================
# ФУНКЦИЯ: ОТПРАВКА ОДНОЙ ЗАПИСИ ИЗ БД (ОБНОВЛЕННАЯ)
# ==============================================

def send_single_receipt_from_db(receipt_id: int = None):
    """Отправка одной конкретной записи из базы данных с получением номера чека"""
    print("\n" + "="*60)
    print("ОТПРАВКА ОДНОЙ ЗАПИСИ ИЗ БАЗЫ ДАННЫХ С ПОЛУЧЕНИЕМ НОМЕРА ЧЕКА")
    print("="*60)
    
    # Сначала тестируем аутентификацию
    if not test_authentication_only():
        print("\nНевозможно продолжить: аутентификация не прошла")
        return
    
    os.environ['HTTP_PROXY'] = PROXY_URL
    os.environ['HTTPS_PROXY'] = PROXY_URL
    
    db_manager = DatabaseManager()
    db_manager.setup_proxy()
    
    print("\n1. Поиск базы данных...")
    db_name = db_manager.find_correct_database()
    if not db_name:
        print("Не найдена подходящая база данных")
        return
    
    print(f"Найдена БД: {db_name}")
    
    # Если receipt_id не указан, запрашиваем у пользователя
    if receipt_id is None:
        try:
            # Сначала покажем несколько записей для примера
            print("\nПример записей в базе данных (первые 10):")
            sample_receipts = db_manager.get_receipts_from_db(limit=10)
            
            if not sample_receipts:
                print("Не удалось получить записи из БД")
                return
            
            print("\nДоступные записи (пример):")
            print("="*60)
            print(f"{'ID':<10} {'Дата':<20} {'Клиент':<30} {'Сумма':<10} {'Код1С':<15}")
            print("-" * 60)
            
            for receipt in sample_receipts:
                receipt_id_val = receipt.get('id', 'N/A')
                date_val = receipt.get('date_doc', 'N/A')
                client_val = str(receipt.get('name_cl', 'N/A'))[:28]
                sum_val = receipt.get('snds', 0)
                code1c_val = receipt.get('code1c', 'N/A')
                
                print(f"{receipt_id_val:<10} {str(date_val)[:19]:<20} {client_val:<30} {sum_val:<10.2f} {code1c_val:<15}")
            
            print("="*60)
            
            # Запрашиваем ID - можно ввести ЛЮБОЙ ID из базы данных
            print("\n" + "="*60)
            print("ВАЖНО: Вы можете ввести ЛЮБОЙ ID из базы данных!")
            print("Не только из показанных выше.")
            print("="*60)
            
            # Также спросим о настройках ожидания фискализации
            print("\nНастройки фискализации:")
            print("1. Быстрая отправка (без ожидания результата)")
            print("2. Стандартное ожидание (30 секунд)")
            print("3. Расширенное ожидание (60 секунд)")
            wait_choice = input("Выберите режим (1-3, по умолчанию 2): ").strip()
            
            if wait_choice == "1":
                wait_for_result = False
                timeout_seconds = 0
                wait_mode = "БЫСТРАЯ ОТПРАВКА"
            elif wait_choice == "3":
                wait_for_result = True
                timeout_seconds = 60
                wait_mode = "РАСШИРЕННОЕ ОЖИДАНИЕ (60 сек)"
            else:
                wait_for_result = True
                timeout_seconds = 30
                wait_mode = "СТАНДАРТНОЕ ОЖИДАНИЕ (30 сек)"
            
            receipt_id_input = input("\nВведите ID записи для отправки (или 0 для отмены): ").strip()
            
            if receipt_id_input == '0':
                print("Операция отменена")
                return
            
            try:
                receipt_id = int(receipt_id_input)
            except ValueError:
                print("Некорректный ID. Используйте числовое значение.")
                return
            
        except Exception as e:
            print(f"Ошибка при вводе ID: {e}")
            return
    else:
        # Если receipt_id передан, используем стандартные настройки
        wait_for_result = True
        timeout_seconds = 30
        wait_mode = "СТАНДАРТНОЕ ОЖИДАНИЕ (30 сек)"
    
    # Теперь ищем конкретную запись по ID
    print(f"\n2. Поиск записи с ID={receipt_id} в БД...")
    
    # Получаем запись по конкретному ID
    receipts = db_manager.get_receipts_from_db(receipt_id=receipt_id)
    
    if not receipts:
        print(f"\n✗ Запись с ID={receipt_id} не найдена в базе данных.")
        
        # Покажем диапазон доступных ID
        print("\nПроверка доступного диапазона ID...")
        conn = db_manager.get_connection()
        if conn:
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT MIN(id) as min_id, MAX(id) as max_id FROM io_check_export")
                range_data = cursor.fetchone()
                if range_data:
                    min_id = range_data.get('min_id')
                    max_id = range_data.get('max_id')
                    print(f"Доступный диапазон ID: от {min_id} до {max_id}")
                    
                    # Также покажем ближайшие записи
                    print("\nПоиск ближайших доступных ID...")
                    cursor.execute("""
                        SELECT TOP 5 id, date_doc, name_cl, snds, code1c 
                        FROM io_check_export 
                        WHERE id >= %s 
                        ORDER BY id
                    """, (max(1, receipt_id - 5),))
                    nearby_records = cursor.fetchall()
                    
                    if nearby_records:
                        print("Ближайшие доступные записи:")
                        for rec in nearby_records:
                            print(f"  ID: {rec['id']}, Дата: {rec['date_doc']}, Клиент: {rec['name_cl'][:20]}..., Сумма: {rec['snds']}, Код1С: {rec['code1c']}")
                    
            except Exception as e:
                print(f"Не удалось получить диапазон ID: {e}")
            finally:
                conn.close()
        
        return
    
    # Если запись найдена, продолжаем обработку
    receipt_data = receipts[0]
    print(f"✓ Найдена запись ID: {receipt_data.get('id')}")
    print(f"  Клиент: {receipt_data.get('name_cl')}")
    print(f"  Дата: {receipt_data.get('date_doc')}")
    print(f"  Сумма: {receipt_data.get('snds')} руб.")
    print(f"  НДС: {receipt_data.get('v_nds')}%")
    print(f"  Advance: {receipt_data.get('advance')}")
    print(f"  Код1С: {receipt_data.get('code1c')}")
    
    api = InitproKassaAPI(
        login=LOGIN,
        password=PASSWORD,
        group_code=GROUP_CODE,
        api_version="v4"
    )
    
    print("\n3. Получение токена API...")
    token = api.get_auth_token(method="GET")
    if not token:
        print("Пробуем метод POST...")
        token = api.get_auth_token(method="POST")
    
    if not token:
        print("Не удалось получить токен авторизации")
        return
    
    print("Токен API получен")
    
    converter = ReceiptConverter(db_manager)
    
    print(f"\n4. Проверка записи...")
    skip, reason = converter.should_skip_receipt(receipt_data)
    if skip:
        print(f"Невозможно отправить запись: {reason}")
        return
    
    advance_value = receipt_data.get('advance')
    if advance_value == 1:
        payment_type = "advance"
        payment_type_name = "АВАНС"
    elif advance_value == 0:
        payment_type = "full_payment"
        payment_type_name = "ПОЛНЫЙ РАСЧЕТ"
    elif advance_value == 2:
        payment_type = "partial_payment"
        payment_type_name = "ЧАСТИЧНЫЙ РАСЧЕТ"
    elif advance_value == 3:
        payment_type = "credit_payment"
        payment_type_name = "ОПЛАТА КРЕДИТА"
    else:
        payment_type = "full_payment"
        payment_type_name = f"НЕИЗВЕСТНО (advance={advance_value})"
    
    print(f"   Тип оплаты: {payment_type_name}")
    print(f"   Сумма: {receipt_data.get('snds')} руб.")
    print(f"   НДС: {receipt_data.get('v_nds')}%")
    print(f"   Клиент: {receipt_data.get('name_cl')}")
    print(f"   Email клиента: {receipt_data.get('email')}")
    print(f"   Код1С: {receipt_data.get('code1c')}")
    
    # Покажем найденное название услуги
    code1c = receipt_data.get('code1c')
    if code1c and advance_value != 1:
        service_name = converter.get_service_name(code1c)
        if service_name:
            print(f"   Название услуги из to_ao: {service_name}")
        else:
            print(f"   Название услуги для кода {code1c} не найдено в to_ao")
    
    print("\n5. Преобразование данных для API...")
    api_receipt = converter.convert_db_to_api_v4(receipt_data, operation="sell")
    
    print("\n6. Просмотр данных перед отправкой:")
    print(f"Режим: {wait_mode}")
    print(f"Внешний ID: {api_receipt.get('external_id')}")
    print(f"Сумма: {api_receipt['receipt']['total']} руб.")
    print(f"Клиент: {api_receipt['receipt']['client']['name']}")
    print(f"Email: {api_receipt['receipt']['client']['email']}")
    print(f"Название услуги: {api_receipt['receipt']['items'][0]['name']}")
    
    confirm = input("\nПродолжить отправку? (y/n): ").strip().lower()
    if confirm != 'y':
        print("Отправка отменена")
        return
    
    print("\n7. Отправка в Инитпро-Касса...")
    
    # ИСПОЛЬЗУЕМ НОВЫЙ ПАРАМЕТР wait_for_result
    success, result = api.register_receipt(
        api_receipt, 
        operation="sell",
        wait_for_result=wait_for_result,
        timeout_seconds=timeout_seconds
    )
    
    if success:
        print(f"\n✓ УСПЕШНО! Чек отправлен.")
        print(f"   UUID: {result.get('uuid')}")
        print(f"   Статус: {result.get('status')}")
        
        # Проверяем, есть ли информация о фискализации
        if 'receipt_info' in result:
            receipt_info = result['receipt_info']
            
            print(f"\nФИСКАЛЬНЫЕ ДАННЫЕ:")
            print(f"   Номер чека (в смене): {receipt_info.get('fiscal_receipt_number')}")
            print(f"   Номер ФД: {receipt_info.get('fiscal_document_number')}")
            print(f"   Номер смены: {receipt_info.get('shift_number')}")
            print(f"   Дата чека: {receipt_info.get('receipt_date')}")
            print(f"   ФПД: {receipt_info.get('fiscal_document_attribute')}")
            print(f"   Рег. номер ККТ: {receipt_info.get('ecr_registration_number')}")
            print(f"   Номер ФН: {receipt_info.get('fn_number')}")
            print(f"   Сумма: {receipt_info.get('total')} руб.")
            
            # Формируем удобный для чтения отчет
            print(f"\n" + "="*60)
            print("КРАТКИЙ ОТЧЕТ:")
            print("="*60)
            print(f"Номер чека: {receipt_info.get('fiscal_receipt_number')}")
            print(f"Дата: {receipt_info.get('receipt_date')}")
            print(f"Сумма: {receipt_info.get('total')} руб.")
            print(f"ФПД: {receipt_info.get('fiscal_document_attribute')}")
            print(f"Название: {api_receipt['receipt']['items'][0]['name']}")
            print(f"Ссылка для проверки: http://kassa.initpro.ru/lk/check-bill/{result.get('uuid')}")
            print("="*60)
        else:
            print(f"   Статус обработки: {result.get('status')}")
            
            # Если нет receipt_info, но есть payload в ответе
            payload = result.get('payload')
            if payload:
                print(f"   Номер чека: {payload.get('fiscal_receipt_number')}")
                print(f"   Номер ФД: {payload.get('fiscal_document_number')}")
    else:
        print(f"\n✗ ОШИБКА отправки чека:")
        if isinstance(result, dict):
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(result)
    
    # Сохраняем результат в файл
    result_info = {
        "db_id": receipt_data.get('id'),
        "payment_type": payment_type,
        "payment_type_name": payment_type_name,
        "advance_value": advance_value,
        "code1c": code1c,
        "success": success,
        "api_result": result,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "wait_mode": wait_mode,
        "wait_for_result": wait_for_result,
        "timeout_seconds": timeout_seconds,
        "item_name": api_receipt['receipt']['items'][0]['name']
    }
    
    # Если есть информация о фискализации, добавляем её
    if 'receipt_info' in result:
        result_info['receipt_info'] = result['receipt_info']
    
    results_dir = os.path.join(OUTPUT_BASE_DIR, "results")
    if not os.path.exists(results_dir):
        os.makedirs(results_dir)
    
    filename = os.path.join(results_dir, f"single_receipt_{receipt_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")
    
    with open(filename, "w", encoding="utf-8") as f:
        json.dump([result_info], f, ensure_ascii=False, indent=2, default=str)
    
    print(f"\nРезультат сохранен в: {filename}")

# ==============================================
# ФУНКЦИЯ: БЫСТРАЯ ОТПРАВКА С ПОЛУЧЕНИЕМ НОМЕРА ЧЕКА
# ==============================================

def send_and_get_receipt_number():
    """Быстрая отправка чека с получением номера чека"""
    print("\n" + "="*60)
    print("БЫСТРАЯ ОТПРАВКА С ПОЛУЧЕНИЕМ НОМЕРА ЧЕКА")
    print("="*60)
    
    # Сначала тестируем аутентификацию
    if not test_authentication_only():
        print("\nНевозможно продолжить: аутентификация не прошла")
        return
    
    # Запрашиваем данные у пользователя
    print("\nВведите данные для чека:")
    item_name = input("Наименование товара/услуги: ").strip() or "Тестовый товар"
    try:
        amount = float(input("Сумма (руб): ").strip() or "0.01")
    except ValueError:
        print("Некорректная сумма. Используется 0.01 руб.")
        amount = 0.01
    
    client_email = input("Email клиента: ").strip() or "test@example.com"
    client_name = input("Имя клиента: ").strip() or "Тестовый Клиент"
    
    print("\nНастройки ожидания фискализации:")
    print("1. Стандартное ожидание (30 секунд)")
    print("2. Расширенное ожидание (60 секунд)")
    print("3. Максимальное ожидание (90 секунд)")
    
    wait_choice = input("Выберите режим ожидания (1-3, по умолчанию 1): ").strip()
    
    if wait_choice == "2":
        timeout_seconds = 60
    elif wait_choice == "3":
        timeout_seconds = 90
    else:
        timeout_seconds = 30
    
    print(f"\nРежим ожидания: {timeout_seconds} секунд")
    
    api = InitproKassaAPI(
        login=LOGIN,
        password=PASSWORD,
        group_code=GROUP_CODE,
        api_version="v4"
    )
    api.setup_proxy()
    
    # Создаем простой чек
    current_time = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    external_id = f"quick_{int(time.time())}"
    
    quick_receipt = {
        "timestamp": current_time,
        "external_id": external_id,
        "service": {"callback_url": ""},
        "receipt": {
            "client": {
                "email": client_email,
                "name": client_name
            },
            "company": {
                "email": COMPANY_CONFIG["email"],
                "sno": "osn",
                "inn": COMPANY_CONFIG["inn"],
                "payment_address": COMPANY_CONFIG["payment_address"]
            },
            "items": [{
                "name": item_name[:128],
                "price": amount,
                "quantity": 1.0,
                "sum": amount,
                "measurement_unit": "шт.",
                "payment_method": "full_payment",
                "payment_object": "commodity",
                "vat": {"type": "vat22", "sum": 0.00}
            }],
            "payments": [{"type": 1, "sum": amount}],
            "total": amount
        }
    }
    
    print(f"\nДанные чека:")
    print(f"  Наименование: {item_name}")
    print(f"  Сумма: {amount} руб.")
    print(f"  Клиент: {client_name}")
    print(f"  Email: {client_email}")
    print(f"  Внешний ID: {external_id}")
    
    confirm = input("\nОтправить чек? (y/n): ").strip().lower()
    if confirm != 'y':
        print("Отправка отменена")
        return
    
    print(f"\nОтправка чека с ожиданием фискализации...")
    success, result = api.register_receipt(
        quick_receipt, 
        operation="sell",
        wait_for_result=True,
        timeout_seconds=timeout_seconds
    )
    
    if success and 'receipt_info' in result:
        receipt_info = result['receipt_info']
        
        print(f"\n" + "="*60)
        print("ЧЕК УСПЕШНО ЗАФИСКАЛИЗИРОВАН!")
        print("="*60)
        print(f"✓ Номер чека: {receipt_info.get('fiscal_receipt_number')}")
        print(f"✓ Номер ФД: {receipt_info.get('fiscal_document_number')}")
        print(f"✓ Дата: {receipt_info.get('receipt_date')}")
        print(f"✓ Сумма: {receipt_info.get('total')} руб.")
        print(f"✓ ФПД: {receipt_info.get('fiscal_document_attribute')}")
        print(f"✓ Рег. номер ККТ: {receipt_info.get('ecr_registration_number')}")
        print(f"✓ Номер ФН: {receipt_info.get('fn_number')}")
        print(f"✓ Смена: {receipt_info.get('shift_number')}")
        print(f"✓ UUID: {result.get('uuid')}")
        print("="*60)
        
        # Ссылка для просмотра чека
        print(f"\nСсылка для проверки чека:")
        print(f"http://kassa.initpro.ru/lk/check-bill/{result.get('uuid')}")
        
        # Сохраняем результат
        result_data = {
            "receipt_data": quick_receipt,
            "fiscal_info": receipt_info,
            "full_response": result,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }
        
        results_dir = os.path.join(OUTPUT_BASE_DIR, "results")
        if not os.path.exists(results_dir):
            os.makedirs(results_dir)
        
        filename = os.path.join(results_dir, f"quick_receipt_{external_id}.json")
        with open(filename, "w", encoding="utf-8") as f:
            json.dump(result_data, f, ensure_ascii=False, indent=2, default=str)
        
        print(f"\nДанные сохранены в: {filename}")
    else:
        print(f"\n✗ Ошибка: {result.get('error', 'Неизвестная ошибка')}")

# ==============================================
# ОСНОВНЫЕ ФУНКЦИИ ОБРАБОТКИ
# ==============================================

def test_single_receipt_v4():
    """Тестирование отправки одного чека по API v4"""
    print("\n" + "="*60)
    print("ТЕСТИРОВАНИЕ ОТПРАВКИ ЧЕКА ПО API v4 (ФФД 1.05)")
    print("="*60)
    
    # Сначала тестируем аутентификацию
    if not test_authentication_only():
        print("\nНевозможно продолжить: аутентификация не прошла")
        return
    
    print("\n" + "="*60)
    print("ТЕСТИРОВАНИЕ ОТПРАВКИ ЧЕКА")
    print("="*60)
    
    api = InitproKassaAPI(
        login=LOGIN,
        password=PASSWORD,
        group_code=GROUP_CODE,
        api_version="v4"
    )
    api.setup_proxy()
    
    converter = ReceiptConverter()
    test_types = ["full_payment", "advance"]
    
    for payment_type in test_types:
        print(f"\n{'='*50}")
        print(f"Тестирование типа оплаты: {payment_type}")
        print('='*50)
        
        test_receipt = converter.create_test_receipt_v4(payment_type=payment_type)
        
        print(f"\nТестовый чек ({payment_type}):")
        print(json.dumps(test_receipt, ensure_ascii=False, indent=2)[:500] + "...")
        
        print(f"\nОтправка чека ({payment_type})...")
        success, result = api.register_receipt(
            test_receipt, 
            operation="sell",
            wait_for_result=True,
            timeout_seconds=30
        )
        
        if success:
            print("✓ Чек успешно отправлен!")
            uuid = result.get('uuid')
            status = result.get('status')
            print(f"   UUID: {uuid}")
            print(f"   Статус: {status}")
            
            if 'receipt_info' in result:
                receipt_info = result['receipt_info']
                print(f"   Номер чека: {receipt_info.get('fiscal_receipt_number')}")
                print(f"   Номер ФД: {receipt_info.get('fiscal_document_number')}")
                print(f"   ФПД: {receipt_info.get('fiscal_document_attribute')}")
        else:
            print("✗ Ошибка отправки чека:")
            if isinstance(result, dict):
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(result)
        
        if payment_type != test_types[-1]:
            time.sleep(2)

# ==============================================
# ФУНКЦИЯ: ЗАГРУЗКА ВСЕХ ЗАПИСЕЙ С АВТОСОХРАНЕНИЕМ НОМЕРА ЧЕКА
# ==============================================

def process_all_receipts_automatic():
    """Автоматическая загрузка ВСЕХ записей из БД с сохранением номера чека после каждой отправки"""
    print("\n" + "="*60)
    print("АВТОМАТИЧЕСКАЯ ЗАГРУЗКА ВСЕХ ЗАПИСЕЙ ИЗ БАЗЫ ДАННЫХ")
    print("="*60)
    print("Особенности:")
    print("1. Загружаются ВСЕ записи из таблицы io_check_export")
    print("2. После каждого чека сразу сохраняется номер чека")
    print("3. Не требуется ручной ввод количества")
    print("4. Программа автоматически продолжает после сбоев")
    print("="*60)
    
    # Сначала тестируем аутентификацию
    if not test_authentication_only():
        print("\nНевозможно продолжить: аутентификация не прошла")
        return
    
    os.environ['HTTP_PROXY'] = PROXY_URL
    os.environ['HTTPS_PROXY'] = PROXY_URL
    
    db_manager = DatabaseManager()
    db_manager.setup_proxy()
    
    print("\n1. Поиск базы данных...")
    db_name = db_manager.find_correct_database()
    if not db_name:
        print("Не найдена подходящая база данных")
        return
    
    print(f"Найдена БД: {db_name}")
    
    # Создаем сессионный каталог
    session_timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    session_dir = os.path.join(OUTPUT_BASE_DIR, "results", f"full_auto_{session_timestamp}")
    os.makedirs(session_dir, exist_ok=True)
    
    print(f"\n2. Создание каталога для результатов: {session_dir}")
    
    # Создаем главный файл с номерами чеков
    receipts_csv_file = os.path.join(session_dir, "all_receipt_numbers.csv")
    with open(receipts_csv_file, "w", encoding="utf-8") as f:
        f.write("ID_БД;Внешний_ID;№_чека;№_ФД;ФПД;Дата_чека;Сумма;Тип_оплаты;Клиент;Статус\n")
    
    # Создаем файл прогресса
    progress_file = os.path.join(session_dir, "progress.txt")
    
    # Подсчет общего количества записей
    print("\n3. Подсчет общего количества записей...")
    conn = db_manager.get_connection()
    if not conn:
        print("Не удалось подключиться к БД")
        return
    
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as total_count FROM io_check_export")
        count_result = cursor.fetchone()
        total_records = count_result['total_count'] if count_result else 0
        
        if total_records == 0:
            print("Нет записей для обработки")
            return
        
        print(f"Всего записей в БД: {total_records}")
        
        # Также получим диапазон дат
        cursor.execute("SELECT MIN(date_doc) as min_date, MAX(date_doc) as max_date FROM io_check_export")
        date_range = cursor.fetchone()
        min_date = date_range['min_date']
        max_date = date_range['max_date']
        
        if min_date and max_date:
            min_str = min_date.strftime("%d.%m.%Y") if isinstance(min_date, datetime) else str(min_date)
            max_str = max_date.strftime("%d.%m.%Y") if isinstance(max_date, datetime) else str(max_date)
            print(f"Диапазон дат: с {min_str} по {max_str}")
        
    except Exception as e:
        print(f"Ошибка при подсчете записей: {e}")
        return
    finally:
        conn.close()
    
    print(f"\n4. Настройки автоматической обработки:")
    print("   - Таймаут ожидания: 60 секунд")
    print("   - Интервал опроса: 2 секунды")
    print("   - Пауза между чеками: 1 секунда")
    print("   - Автосохранение номера чека после каждой отправки")
    
    # Настройки
    timeout_seconds = 60
    poll_interval = 2
    pause_between = 1
    
    # Инициализация API
    api = InitproKassaAPI(
        login=LOGIN,
        password=PASSWORD,
        group_code=GROUP_CODE,
        api_version="v4"
    )
    
    print("\n5. Получение токена API...")
    token = api.get_auth_token(method="GET")
    if not token:
        print("Пробуем метод POST...")
        token = api.get_auth_token(method="POST")
    
    if not token:
        print("Не удалось получить токен авторизации")
        return
    
    print("Токен API получен")
    
    converter = ReceiptConverter(db_manager)
    
    # Получаем ВСЕ записи из БД
    print(f"\n6. Получение ВСЕХ записей из БД ({total_records} записей)...")
    all_receipts = db_manager.get_receipts_from_db(limit=None)
    
    if not all_receipts or len(all_receipts) == 0:
        print("Не удалось получить записи из БД")
        return
    
    print(f"Получено записей: {len(all_receipts)}")
    
    # Статистика
    processed_count = 0
    skipped_count = 0
    error_count = 0
    success_with_receipts = 0
    
    # Файл для детального лога
    detailed_log_file = os.path.join(session_dir, "detailed_log.txt")
    with open(detailed_log_file, "w", encoding="utf-8") as log:
        log.write(f"АВТОМАТИЧЕСКАЯ ЗАГРУЗКА ВСЕХ ЧЕКОВ\n")
        log.write(f"Дата начала: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        log.write(f"Всего записей в БД: {total_records}\n")
        log.write("="*80 + "\n\n")
    
    print("\n7. НАЧАЛО АВТОМАТИЧЕСКОЙ ОБРАБОТКИ...")
    print(f"Всего к обработке: {len(all_receipts)} чеков")
    print("="*60)
    
    start_time = time.time()
    
    for i, receipt_data in enumerate(all_receipts, 1):
        current_time = time.time()
        elapsed_hours = (current_time - start_time) / 3600
        
        print(f"\n[#{i}/{len(all_receipts)}] Чек ID: {receipt_data.get('id')}")
        print(f"   Прошло времени: {elapsed_hours:.2f} часов")
        print(f"   Прогресс: {(i/len(all_receipts))*100:.1f}%")
        print("-" * 40)
        
        # Логируем в детальный лог
        with open(detailed_log_file, "a", encoding="utf-8") as log:
            log.write(f"[{i}/{len(all_receipts)}] Чек ID: {receipt_data.get('id')} | ")
            log.write(f"Клиент: {receipt_data.get('name_cl', '')[:30]} | ")
            log.write(f"Сумма: {receipt_data.get('snds', 0)} руб. | ")
            log.write(f"Advance: {receipt_data.get('advance', 'N/A')} | ")
            log.write(f"Дата: {receipt_data.get('date_doc', 'N/A')}\n")
        
        # Проверяем, нужно ли пропустить чек
        skip, reason = converter.should_skip_receipt(receipt_data)
        if skip:
            print(f"ПРОПУСК: {reason}")
            
            with open(detailed_log_file, "a", encoding="utf-8") as log:
                log.write(f"  ПРОПУЩЕНО: {reason}\n")
            
            skipped_count += 1
            continue
        
        # Определяем тип оплаты
        advance_value = receipt_data.get('advance')
        if advance_value == 1:
            payment_type = "advance"
            payment_type_name = "АВАНС"
        elif advance_value == 0:
            payment_type = "full_payment"
            payment_type_name = "ПОЛНЫЙ РАСЧЕТ"
        elif advance_value == 2:
            payment_type = "partial_payment"
            payment_type_name = "ЧАСТИЧНЫЙ РАСЧЕТ"
        elif advance_value == 3:
            payment_type = "credit_payment"
            payment_type_name = "ОПЛАТА КРЕДИТА"
        else:
            payment_type = "full_payment"
            payment_type_name = f"НЕИЗВЕСТНО (advance={advance_value})"
        
        print(f"   Тип оплаты: {payment_type_name}")
        print(f"   Сумма: {receipt_data.get('snds')} руб.")
        print(f"   Клиент: {receipt_data.get('name_cl', '')[:50]}")
        
        # Преобразуем данные для API
        try:
            api_receipt = converter.convert_db_to_api_v4(receipt_data, operation="sell")
        except Exception as e:
            print(f"ОШИБКА преобразования: {e}")
            
            with open(detailed_log_file, "a", encoding="utf-8") as log:
                log.write(f"  ОШИБКА ПРЕОБРАЗОВАНИЯ: {e}\n")
            
            error_count += 1
            continue
        
        # Отправляем чек
        print(f"   Отправка...")
        
        try:
            success, result = api.register_receipt(
                api_receipt, 
                operation="sell",
                wait_for_result=True,
                timeout_seconds=timeout_seconds
            )
            
            processed_count += 1
            
            # Обрабатываем результат
            if success:
                print(f"   ✓ УСПЕШНО!")
                
                uuid = result.get('uuid', 'N/A')
                status = result.get('status', 'N/A')
                
                print(f"     UUID: {uuid}")
                print(f"     Статус: {status}")
                
                # Проверяем, есть ли информация о фискализации
                receipt_number = None
                fd_number = None
                fpd = None
                receipt_date = None
                receipt_sum = None
                
                if 'receipt_info' in result:
                    receipt_info = result['receipt_info']
                    receipt_number = receipt_info.get('fiscal_receipt_number')
                    fd_number = receipt_info.get('fiscal_document_number')
                    fpd = receipt_info.get('fiscal_document_attribute')
                    receipt_date = receipt_info.get('receipt_date')
                    receipt_sum = receipt_info.get('total')
                    
                    if receipt_number:
                        print(f"     № чека: {receipt_number}")
                        print(f"     № ФД: {fd_number}")
                        print(f"     ФПД: {fpd}")
                        print(f"     Дата: {receipt_date}")
                        print(f"     Сумма: {receipt_sum} руб.")
                        
                        success_with_receipts += 1
                
                # Сохраняем номер чека в CSV файл сразу после отправки
                with open(receipts_csv_file, "a", encoding="utf-8") as f:
                    f.write(f"{receipt_data.get('id')};")
                    f.write(f"{api_receipt.get('external_id')};")
                    f.write(f"{receipt_number if receipt_number else 'N/A'};")
                    f.write(f"{fd_number if fd_number else 'N/A'};")
                    f.write(f"{fpd if fpd else 'N/A'};")
                    f.write(f"{receipt_date if receipt_date else 'N/A'};")
                    f.write(f"{receipt_sum if receipt_sum else receipt_data.get('snds', 'N/A')};")
                    f.write(f"{payment_type_name};")
                    f.write(f"{receipt_data.get('name_cl', 'N/A').replace(';', ',')};")
                    f.write(f"{'УСПЕШНО' if receipt_number else 'ОТПРАВЛЕНО (без номера)'}\n")
                
                # Сохраняем детальную информацию о чеке
                receipt_file = os.path.join(session_dir, f"receipt_{receipt_data.get('id')}.json")
                receipt_data_to_save = {
                    "db_id": receipt_data.get('id'),
                    "payment_type": payment_type_name,
                    "advance_value": advance_value,
                    "client": receipt_data.get('name_cl'),
                    "amount": receipt_data.get('snds'),
                    "api_request": api_receipt,
                    "api_response": result,
                    "receipt_info": {
                        "fiscal_receipt_number": receipt_number,
                        "fiscal_document_number": fd_number,
                        "fiscal_document_attribute": fpd,
                        "receipt_date": receipt_date,
                        "total": receipt_sum
                    },
                    "processing_timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "success": True
                }
                
                with open(receipt_file, "w", encoding="utf-8") as f:
                    json.dump(receipt_data_to_save, f, ensure_ascii=False, indent=2, default=str)
                
                # Логируем успех
                with open(detailed_log_file, "a", encoding="utf-8") as log:
                    log.write(f"  УСПЕШНО: ")
                    if receipt_number:
                        log.write(f"№ чека: {receipt_number} | ФПД: {fpd}\n")
                    else:
                        log.write(f"UUID: {uuid} | Статус: {status}\n")
                
                print(f"     ✓ Данные сохранены")
                
            else:
                # Обработка ошибки
                error_msg = "Неизвестная ошибка"
                if isinstance(result, dict):
                    error_msg = result.get('error', {}).get('text', str(result))
                
                print(f"     ✗ ОШИБКА: {error_msg[:100]}")
                
                error_count += 1
                
                # Сохраняем информацию об ошибке
                error_file = os.path.join(session_dir, f"error_{receipt_data.get('id')}.json")
                error_data_to_save = {
                    "db_id": receipt_data.get('id'),
                    "payment_type": payment_type_name,
                    "advance_value": advance_value,
                    "client": receipt_data.get('name_cl'),
                    "amount": receipt_data.get('snds'),
                    "api_request": api_receipt,
                    "api_response": result,
                    "error_info": error_msg,
                    "processing_timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "success": False
                }
                
                with open(error_file, "w", encoding="utf-8") as f:
                    json.dump(error_data_to_save, f, ensure_ascii=False, indent=2, default=str)
                
                # Логируем ошибку
                with open(detailed_log_file, "a", encoding="utf-8") as log:
                    log.write(f"  ОШИБКА: {error_msg[:200]}\n")
                
                # Также записываем ошибку в CSV
                with open(receipts_csv_file, "a", encoding="utf-8") as f:
                    f.write(f"{receipt_data.get('id')};")
                    f.write(f"{api_receipt.get('external_id')};")
                    f.write(f"N/A;N/A;N/A;N/A;N/A;")
                    f.write(f"{payment_type_name};")
                    f.write(f"{receipt_data.get('name_cl', 'N/A').replace(';', ',')};")
                    f.write(f"ОШИБКА: {error_msg[:50]}\n")
        
        except Exception as e:
            print(f"   ✗ КРИТИЧЕСКАЯ ОШИБКА: {e}")
            
            with open(detailed_log_file, "a", encoding="utf-8") as log:
                log.write(f"  КРИТИЧЕСКАЯ ОШИБКА: {e}\n")
            
            error_count += 1
            
            # Сохраняем информацию о критической ошибке
            with open(receipts_csv_file, "a", encoding="utf-8") as f:
                f.write(f"{receipt_data.get('id')};")
                f.write(f"N/A;N/A;N/A;N/A;N/A;N/A;")
                f.write(f"{payment_type_name};")
                f.write(f"{receipt_data.get('name_cl', 'N/A').replace(';', ',')};")
                f.write(f"КРИТИЧЕСКАЯ ОШИБКА: {str(e)[:50]}\n")
        
        # Обновляем файл прогресса
        with open(progress_file, "w", encoding="utf-8") as pf:
            pf.write(f"АВТОМАТИЧЕСКАЯ ОБРАБОТКА ЧЕКОВ\n")
            pf.write(f"Дата обновления: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            pf.write(f"Всего записей: {len(all_receipts)}\n")
            pf.write(f"Обработано: {processed_count}\n")
            pf.write(f"Успешно с номерами: {success_with_receipts}\n")
            pf.write(f"С ошибками: {error_count}\n")
            pf.write(f"Пропущено: {skipped_count}\n")
            pf.write(f"Текущий прогресс: {i}/{len(all_receipts)} ({i/len(all_receipts)*100:.1f}%)\n")
            pf.write(f"Прошло времени: {elapsed_hours:.2f} часов\n")
            pf.write(f"Осталось примерно: {(len(all_receipts)-i)*pause_between/3600:.2f} часов\n")
        
        # Пауза между чеками
        if i < len(all_receipts):
            print(f"   Пауза {pause_between} сек...")
            time.sleep(pause_between)
    
    # Завершение обработки
    end_time = time.time()
    total_time_hours = (end_time - start_time) / 3600
    
    print("\n" + "="*60)
    print("АВТОМАТИЧЕСКАЯ ОБРАБОТКА ЗАВЕРШЕНА!")
    print("="*60)
    print(f"Общее время обработки: {total_time_hours:.2f} часов")
    print(f"Всего записей: {len(all_receipts)}")
    print(f"Обработано (отправлено в API): {processed_count}")
    print(f"Пропущено: {skipped_count}")
    print(f"Успешно отправлено: {processed_count - error_count}")
    print(f"  Из них с номерами чеков: {success_with_receipts}")
    print(f"С ошибками отправки: {error_count}")
    print("="*60)
    
    # Сохраняем финальную статистику
    stats_file = os.path.join(session_dir, "final_statistics.txt")
    with open(stats_file, "w", encoding="utf-8") as f:
        f.write("ИТОГОВАЯ СТАТИСТИКА АВТОМАТИЧЕСКОЙ ОБРАБОТКИ\n")
        f.write("="*60 + "\n")
        f.write(f"Дата начала: {datetime.fromtimestamp(start_time).strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Дата окончания: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Общее время: {total_time_hours:.2f} часов\n")
        f.write("-"*60 + "\n")
        f.write(f"Всего записей в БД: {len(all_receipts)}\n")
        f.write(f"Обработано (отправлено в API): {processed_count}\n")
        f.write(f"Пропущено (не отправлено): {skipped_count}\n")
        f.write(f"Успешно отправлено: {processed_count - error_count}\n")
        f.write(f"С номерами чеков: {success_with_receipts}\n")
        f.write(f"С ошибками отправки: {error_count}\n")
        f.write("-"*60 + "\n")
        
        if success_with_receipts > 0:
            f.write("\nПОСЛЕДНИЕ 20 НОМЕРОВ ЧЕКОВ:\n")
            f.write("-"*60 + "\n")
            
            # Читаем последние 20 строк из CSV файла
            try:
                with open(receipts_csv_file, "r", encoding="utf-8") as csv:
                    lines = csv.readlines()
                    # Пропускаем заголовок и берем последние 20 записей
                    receipt_lines = [line.strip() for line in lines[1:] if 'УСПЕШНО' in line or 'ОТПРАВЛЕНО' in line]
                    last_receipts = receipt_lines[-20:] if len(receipt_lines) > 20 else receipt_lines
                    
                    for line in last_receipts:
                        parts = line.split(';')
                        if len(parts) >= 10:
                            db_id = parts[0]
                            receipt_num = parts[2]
                            fpd = parts[4]
                            amount = parts[6]
                            client = parts[8][:30] if len(parts) > 8 else ''
                            f.write(f"ID {db_id}: №{receipt_num} | ФПД: {fpd} | {amount} руб. | {client}\n")
            except Exception as e:
                f.write(f"Не удалось прочитать номера чеков: {e}\n")
    
    print(f"\nРезультаты сохранены в каталоге: {session_dir}")
    print(f"  - all_receipt_numbers.csv - ВСЕ номера чеков (главный файл)")
    print(f"  - detailed_log.txt - детальный лог обработки")
    print(f"  - progress.txt - текущий прогресс (обновляется в реальном времени)")
    print(f"  - final_statistics.txt - итоговая статистика")
    print(f"  - receipt_*.json - детальная информация по каждому успешному чеку")
    print(f"  - error_*.json - информация по ошибкам")
    
    # Показываем первые 10 номеров чеков для быстрой проверки
    if success_with_receipts > 0:
        print(f"\nПЕРВЫЕ 10 НОМЕРОВ ЧЕКОВ:")
        print("-"*60)
        
        try:
            with open(receipts_csv_file, "r", encoding="utf-8") as csv:
                lines = csv.readlines()
                count = 0
                for line in lines[1:]:  # Пропускаем заголовок
                    if count >= 10:
                        break
                    
                    parts = line.strip().split(';')
                    if len(parts) >= 3 and parts[2] != 'N/A' and parts[2] != '':
                        db_id = parts[0]
                        receipt_num = parts[2]
                        fpd = parts[4]
                        amount = parts[6]
                        print(f"ID {db_id}: №{receipt_num} | ФПД: {fpd} | {amount} руб.")
                        count += 1
        except Exception as e:
            print(f"Ошибка чтения CSV: {e}")
    
    print(f"\n✓ Главный файл с номерами чеков: {receipts_csv_file}")

def process_receipts_from_db_v4(limit: int = None, all_records: bool = False):
    """Основная функция обработки чеков из БД для API v4 с сохранением всех номеров чеков"""
    print("\n" + "="*60)
    print("ОБРАБОТКА ЧЕКОВ ИЗ БАЗЫ ДАННЫХ ДЛЯ API v4")
    print("="*60)
    
    # Сначала тестируем аутентификацию
    if not test_authentication_only():
        print("\nНевозможно продолжить: аутентификация не прошла")
        return
    
    os.environ['HTTP_PROXY'] = PROXY_URL
    os.environ['HTTPS_PROXY'] = PROXY_URL
    
    db_manager = DatabaseManager()
    db_manager.setup_proxy()
    
    print("\n1. Поиск базы данных...")
    db_name = db_manager.find_correct_database()
    if not db_name:
        print("Не найдена подходящая база данных")
        return
    
    print(f"Найдена БД: {db_name}")
    
    # Если нужно все записи, сначала посчитаем сколько их
    if all_records:
        print("\n2. Подсчет общего количества записей...")
        conn = db_manager.get_connection()
        if conn:
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT COUNT(*) as total_count FROM io_check_export")
                count_result = cursor.fetchone()
                total_records = count_result['total_count'] if count_result else 0
                print(f"Всего записей в БД: {total_records}")
                
                if total_records == 0:
                    print("Нет записей для обработки")
                    return
                    
                # Спрашиваем подтверждение для обработки ВСЕХ записей
                print(f"\n⚠ ВНИМАНИЕ: Вы собираетесь отправить ВСЕ {total_records} записей из БД!")
                print("Это может занять значительное время.")
                confirm = input(f"Продолжить отправку всех {total_records} записей? (y/n): ").strip().lower()
                if confirm != 'y':
                    print("Операция отменена")
                    return
                
                limit = total_records  # Устанавливаем лимит на все записи
            except Exception as e:
                print(f"Ошибка при подсчете записей: {e}")
                return
            finally:
                conn.close()
        else:
            print("Не удалось подключиться к БД для подсчета")
            return
    
    print(f"\n2. Получение чеков из БД (лимит: {limit if limit else 'не задан'})...")
    receipts = db_manager.get_receipts_from_db(limit=limit)
    
    if not receipts:
        print("Не удалось получить чеки из БД")
        return
    
    print(f"Получено чеков из БД: {len(receipts)}")
    
    # Настройки обработки
    print("\n3. Настройки обработки:")
    print("1. Стандартная обработка (30 сек ожидания)")
    print("2. Быстрая обработка (15 сек ожидания)")
    print("3. Подробная обработка (60 сек ожидания)")
    
    wait_choice = input("Выберите режим обработки (1-3, по умолчанию 1): ").strip()
    
    if wait_choice == "2":
        timeout_seconds = 15
        poll_interval = 1
        mode_name = "БЫСТРАЯ"
    elif wait_choice == "3":
        timeout_seconds = 60
        poll_interval = 3
        mode_name = "ПОДРОБНАЯ"
    else:
        timeout_seconds = 30
        poll_interval = 2
        mode_name = "СТАНДАРТНАЯ"
    
    print(f"\nРежим: {mode_name}")
    print(f"Таймаут ожидания: {timeout_seconds} секунд")
    print(f"Интервал опроса: {poll_interval} секунд")
    
    # Создаем отдельный каталог для результатов этой сессии
    session_timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    session_dir = os.path.join(OUTPUT_BASE_DIR, "results", f"session_{session_timestamp}")
    os.makedirs(session_dir, exist_ok=True)
    
    print(f"\nКаталог для результатов: {session_dir}")
    
    api = InitproKassaAPI(
        login=LOGIN,
        password=PASSWORD,
        group_code=GROUP_CODE,
        api_version="v4"
    )
    
    print("\n4. Получение токена API...")
    token = api.get_auth_token(method="GET")
    if not token:
        print("Пробуем метод POST...")
        token = api.get_auth_token(method="POST")
    
    if not token:
        print("Не удалось получить токен авторизации")
        return
    
    print("Токен API получен")
    
    converter = ReceiptConverter(db_manager)
    results = []
    skipped_count = 0
    processed_count = 0
    error_count = 0
    success_with_receipts = 0
    
    # Создаем файл для лога обработки
    log_file = os.path.join(session_dir, "processing_log.txt")
    with open(log_file, "w", encoding="utf-8") as log:
        log.write(f"Сессия обработки: {session_timestamp}\n")
        log.write(f"Режим: {mode_name}\n")
        log.write(f"Таймаут: {timeout_seconds} сек\n")
        log.write(f"Количество записей: {len(receipts)}\n")
        log.write("="*80 + "\n\n")
    
    print("\n5. Начало обработки чеков...")
    print(f"Всего к обработке: {len(receipts)} чеков")
    
    for i, receipt_data in enumerate(receipts, 1):
        print(f"\n{'='*60}")
        print(f"[{i}/{len(receipts)}] Обработка чека ID: {receipt_data.get('id')}")
        print('='*60)
        
        # Логируем в файл
        with open(log_file, "a", encoding="utf-8") as log:
            log.write(f"[{i}/{len(receipts)}] Чек ID: {receipt_data.get('id')} | ")
            log.write(f"Клиент: {receipt_data.get('name_cl')[:20]}... | ")
            log.write(f"Сумма: {receipt_data.get('snds')} руб. | ")
            log.write(f"Advance: {receipt_data.get('advance')}\n")
        
        skip, reason = converter.should_skip_receipt(receipt_data)
        if skip:
            print(f"Пропуск чека: {reason}")
            with open(log_file, "a", encoding="utf-8") as log:
                log.write(f"  ПРОПУЩЕНО: {reason}\n")
            
            results.append({
                "db_id": receipt_data.get('id'),
                "skipped": True,
                "reason": reason,
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            })
            skipped_count += 1
            continue
        
        advance_value = receipt_data.get('advance')
        if advance_value == 1:
            payment_type = "advance"
            payment_type_name = "АВАНС"
        elif advance_value == 0:
            payment_type = "full_payment"
            payment_type_name = "ПОЛНЫЙ РАСЧЕТ"
        elif advance_value == 2:
            payment_type = "partial_payment"
            payment_type_name = "ЧАСТИЧНЫЙ РАСЧЕТ"
        elif advance_value == 3:
            payment_type = "credit_payment"
            payment_type_name = "ОПЛАТА КРЕДИТА"
        else:
            payment_type = "full_payment"
            payment_type_name = f"НЕИЗВЕСТНО (advance={advance_value})"
        
        print(f"Тип оплаты: {payment_type_name}")
        print(f"Сумма: {receipt_data.get('snds')} руб.")
        print(f"НДС: {receipt_data.get('v_nds')}%")
        print(f"Клиент: {receipt_data.get('name_cl')}")
        
        print("\nПреобразование данных...")
        api_receipt = converter.convert_db_to_api_v4(receipt_data, operation="sell")
        
        print("\nОтправка в Инитпро-Касса...")
        success, result = api.register_receipt(
            api_receipt, 
            operation="sell",
            wait_for_result=True,
            timeout_seconds=timeout_seconds
        )
        
        result_info = {
            "db_id": receipt_data.get('id'),
            "payment_type": payment_type,
            "payment_type_name": payment_type_name,
            "advance_value": advance_value,
            "success": success,
            "api_result": result,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "external_id": api_receipt.get('external_id')
        }
        
        # Если есть информация о фискализации, добавляем её
        if 'receipt_info' in result:
            receipt_info = result['receipt_info']
            result_info['receipt_info'] = receipt_info
            
            # Сохраняем номер чека отдельно для удобства
            result_info['fiscal_receipt_number'] = receipt_info.get('fiscal_receipt_number')
            result_info['fiscal_document_number'] = receipt_info.get('fiscal_document_number')
            result_info['fiscal_document_attribute'] = receipt_info.get('fiscal_document_attribute')
            result_info['receipt_date'] = receipt_info.get('receipt_date')
            
            success_with_receipts += 1
        
        results.append(result_info)
        processed_count += 1
        
        # Логируем результат в файл
        with open(log_file, "a", encoding="utf-8") as log:
            if success:
                log.write(f"  УСПЕШНО: UUID: {result.get('uuid')}")
                if 'receipt_info' in result:
                    receipt_info = result['receipt_info']
                    log.write(f" | № чека: {receipt_info.get('fiscal_receipt_number')}")
                    log.write(f" | ФПД: {receipt_info.get('fiscal_document_attribute')}")
                log.write("\n")
            else:
                error_msg = result.get('error', {}).get('text', str(result))
                log.write(f"  ОШИБКА: {error_msg[:100]}\n")
        
        if success:
            print(f"✓ Успешно отправлен. UUID: {result.get('uuid')}")
            
            if 'receipt_info' in result:
                receipt_info = result['receipt_info']
                print(f"  Номер чека: {receipt_info.get('fiscal_receipt_number')}")
                print(f"  Номер ФД: {receipt_info.get('fiscal_document_number')}")
                print(f"  ФПД: {receipt_info.get('fiscal_document_attribute')}")
                
                # Сохраняем детальную информацию о чеке в отдельный файл
                receipt_file = os.path.join(session_dir, f"receipt_{receipt_data.get('id')}.json")
                receipt_data_to_save = {
                    "db_data": receipt_data,
                    "api_request": api_receipt,
                    "api_response": result,
                    "fiscal_info": receipt_info,
                    "processing_info": {
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "success": success
                    }
                }
                
                with open(receipt_file, "w", encoding="utf-8") as f:
                    json.dump(receipt_data_to_save, f, ensure_ascii=False, indent=2, default=str)
        else:
            error_msg = "Неизвестная ошибка"
            if isinstance(result, dict):
                error_msg = result.get('error', {}).get('text', str(result))
            print(f"✗ Ошибка: {error_msg}")
            error_count += 1
            
            # Сохраняем информацию об ошибке
            error_file = os.path.join(session_dir, f"error_{receipt_data.get('id')}.json")
            error_data_to_save = {
                "db_data": receipt_data,
                "api_request": api_receipt,
                "api_response": result,
                "error_info": {
                    "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "error": error_msg
                }
            }
            
            with open(error_file, "w", encoding="utf-8") as f:
                json.dump(error_data_to_save, f, ensure_ascii=False, indent=2, default=str)
        
        # Показываем прогресс
        progress = (i / len(receipts)) * 100
        print(f"\nПрогресс: {progress:.1f}% ({i}/{len(receipts)})")
        print(f"Успешно: {processed_count - error_count} | Ошибки: {error_count} | Пропущено: {skipped_count}")
        
        if i < len(receipts):
            # Динамическая пауза в зависимости от режима
            if mode_name == "БЫСТРАЯ":
                time.sleep(0.5)
            else:
                time.sleep(1)
    
    # Сохраняем общие результаты
    print("\n6. Сохранение результатов...")
    
    # 1. Основной файл результатов
    results_file = os.path.join(session_dir, "results_summary.json")
    with open(results_file, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2, default=str)
    
    # 2. Файл с номерами чеков (CSV для удобства)
    csv_file = os.path.join(session_dir, "receipt_numbers.csv")
    with open(csv_file, "w", encoding="utf-8") as f:
        f.write("DB_ID;External_ID;№ чека;№ ФД;ФПД;Дата чека;Сумма;Статус\n")
        
        for result in results:
            if not result.get('skipped') and result.get('success'):
                db_id = result.get('db_id', '')
                external_id = result.get('external_id', '')
                receipt_number = result.get('fiscal_receipt_number', '')
                fd_number = result.get('fiscal_document_number', '')
                fpd = result.get('fiscal_document_attribute', '')
                receipt_date = result.get('receipt_date', '')
                amount = "?"
                
                # Пытаемся найти сумму в данных
                for r in results:
                    if r.get('db_id') == db_id:
                        amount = r.get('api_result', {}).get('payload', {}).get('total', '?')
                        break
                
                status = "УСПЕШНО" if receipt_number else "ОТПРАВЛЕНО (без номера)"
                
                f.write(f"{db_id};{external_id};{receipt_number};{fd_number};{fpd};{receipt_date};{amount};{status}\n")
    
    # 3. Файл статистики
    stats_file = os.path.join(session_dir, "statistics.txt")
    with open(stats_file, "w", encoding="utf-8") as f:
        f.write("СТАТИСТИКА ОБРАБОТКИ ЧЕКОВ\n")
        f.write("="*50 + "\n")
        f.write(f"Дата обработки: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Режим обработки: {mode_name}\n")
        f.write(f"Таймаут ожидания: {timeout_seconds} сек\n")
        f.write(f"Интервал опроса: {poll_interval} сек\n")
        f.write("-"*50 + "\n")
        f.write(f"Всего получено из БД: {len(receipts)}\n")
        f.write(f"Обработано (отправлено в API): {processed_count}\n")
        f.write(f"Пропущено (не отправлено): {skipped_count}\n")
        f.write(f"Успешно отправлено: {processed_count - error_count}\n")
        f.write(f"С номерами чеков: {success_with_receipts}\n")
        f.write(f"С ошибками отправки: {error_count}\n")
        f.write("-"*50 + "\n")
        
        if success_with_receipts > 0:
            f.write("\nНОМЕРА ЧЕКОВ:\n")
            for result in results:
                if not result.get('skipped') and result.get('success') and result.get('fiscal_receipt_number'):
                    f.write(f"ID {result.get('db_id')}: №{result.get('fiscal_receipt_number')} (ФПД: {result.get('fiscal_document_attribute')})\n")
    
    print(f"\nРезультаты сохранены в каталоге: {session_dir}")
    print(f"  - results_summary.json - все результаты в JSON")
    print(f"  - receipt_numbers.csv - номера чеков в CSV")
    print(f"  - statistics.txt - статистика обработки")
    print(f"  - processing_log.txt - лог обработки")
    print(f"  - receipt_*.json - детальная информация по каждому успешному чеку")
    print(f"  - error_*.json - информация по ошибкам")
    
    print("\n" + "="*60)
    print("ИТОГОВАЯ СТАТИСТИКА:")
    print("="*60)
    print(f"Всего получено из БД: {len(receipts)}")
    print(f"Обработано (отправлено в API): {processed_count}")
    print(f"Пропущено (не отправлено): {skipped_count}")
    print(f"Успешно отправлено: {processed_count - error_count}")
    print(f"  Из них с номерами чеков: {success_with_receipts}")
    print(f"С ошибками отправки: {error_count}")
    
    # Показываем первые 10 номеров чеков для быстрой проверки
    if success_with_receipts > 0:
        print(f"\nПЕРВЫЕ 10 НОМЕРОВ ЧЕКОВ:")
        print("-"*60)
        count = 0
        for result in results:
            if count >= 10:
                break
            if not result.get('skipped') and result.get('success') and result.get('fiscal_receipt_number'):
                print(f"ID {result.get('db_id')}: №{result.get('fiscal_receipt_number')} (ФПД: {result.get('fiscal_document_attribute')})")
                count += 1
        
        if success_with_receipts > 10:
            print(f"... и еще {success_with_receipts - 10} чеков")
    
    print(f"\nВсе результаты сохранены в: {session_dir}")

def analyze_advance_values():
    """Анализ значений поля advance в БД"""
    print("\n" + "="*60)
    print("АНАЛИЗ ЗНАЧЕНИЙ ПОЛЯ ADVANCE В БД")
    print("="*60)
    
    os.environ['HTTP_PROXY'] = PROXY_URL
    os.environ['HTTPS_PROXY'] = PROXY_URL
    
    db_manager = DatabaseManager()
    db_manager.setup_proxy()
    
    db_name = db_manager.find_correct_database()
    if not db_name:
        print("Не найдена подходящая база данных")
        return
    
    print(f"Найдена БД: {db_name}")
    
    conn = db_manager.get_connection()
    if not conn:
        return
    
    try:
        cursor = conn.cursor()
        
        query = """
        SELECT TOP 20
            advance,
            COUNT(*) as count,
            MIN(date_doc) as min_date,
            MAX(date_doc) as max_date
        FROM io_check_export
        GROUP BY advance
        ORDER BY advance
        """
        
        print("\nВыполнение запроса анализа...")
        cursor.execute(query)
        results = cursor.fetchall()
        
        if not results:
            print("Нет данных для анализа")
            return
        
        print("\nРАСПРЕДЕЛЕНИЕ ЗНАЧЕНИЙ ПОЛЯ ADVANCE:")
        print("="*60)
        print(f"{'advance':<10} {'Количество':<12} {'Тип оплаты':<20} {'Период':<30}")
        print("-" * 60)
        
        total = 0
        for row in results:
            advance_val = row['advance']
            count = row['count']
            min_date = row['min_date']
            max_date = row['max_date']
            total += count
            
            if advance_val == 1:
                payment_type = "АВАНС (advance)"
            elif advance_val == 0:
                payment_type = "ПОЛНЫЙ РАСЧЕТ (full_payment)"
            elif advance_val == 2:
                payment_type = "ЧАСТИЧНЫЙ РАСЧЕТ (partial_payment)"
            else:
                payment_type = f"НЕИЗВЕСТНО ({advance_val})"
            
            print(f"{advance_val:<10} {count:<12} {payment_type:<20}")
            if min_date and max_date:
                min_str = min_date.strftime("%d.%m.%Y") if isinstance(min_date, datetime) else str(min_date)
                max_str = max_date.strftime("%d.%m.%Y") if isinstance(max_date, datetime) else str(max_date)
                print(f"{'':<10} {'':<12} {'':<20} с {min_str} по {max_str}")
        
        print("=" * 60)
        
        print("\nПРОЦЕНТНОЕ СООТНОШЕНИЕ:")
        for row in results:
            advance_val = row['advance']
            count = row['count']
            percentage = (count / total) * 100 if total > 0 else 0
            
            if advance_val == 1:
                desc = "АВАНС"
            elif advance_val == 0:
                desc = "ПОЛНЫЙ РАСЧЕТ"
            else:
                desc = f"advance={advance_val}"
            
            print(f"  {desc}: {count} записей ({percentage:.1f}%)")
        
        print(f"\nВсего записей: {total}")
        
    except pymssql.Error as e:
        print(f"Ошибка выполнения запроса: {e}")
    finally:
        conn.close()

# ==============================================
# ГЛАВНАЯ ПРОГРАММА
# ==============================================

def main():
    """Главная функция программы"""
    print("="*60)
    print("ПРОГРАММА ЗАГРУЗКИ ЧЕКОВ В ИНИТПРО-КАССА")
    print("Версия: 2.1.2 (по документации от 23.12.2025)")
    print("="*60)
    
    setup_directories()
    
    while True:
        print("\n" + "="*40)
        print("ГЛАВНОЕ МЕНЮ:")
        print("="*40)
        print("1. Тестирование только аутентификации")
        print("2. Тестирование отправки одного тестового чека (API v4)")
        print("3. Отправка ОДНОЙ записи из БД (с получением номера чека)")
        print("4. Загрузка нескольких чеков из БД (API v4)")
        print("5. Быстрая отправка с получением номера чека")
        print("6. АВТОМАТИЧЕСКАЯ загрузка ВСЕХ записей из БД")
        print("7. Анализ значений поля advance в БД")
        print("8. Информация о конфигурации")
        print("9. Выход")
        
        choice = input("\nВаш выбор (1-9): ").strip()
        
        if choice == "1":
            test_authentication_only()
                
        elif choice == "2":
            print("\n" + "="*60)
            print("ТЕСТИРОВАНИЕ ОТПРАВКИ ТЕСТОВОГО ЧЕКА")
            print("="*60)
            print("ВАЖНО: Перед тестированием убедитесь, что:")
            print("1. В COMPANY_CONFIG указаны правильные данные компании")
            print("2. Группа ККТ настроена в личном кабинете Инитпро")
            print("3. Прокси сервер доступен")
            print("="*60)
            
            confirm = input("Продолжить тестирование? (y/n): ").strip().lower()
            if confirm == 'y':
                test_single_receipt_v4()
            else:
                print("Тестирование отменено")
                
        elif choice == "3":
            print("\n" + "="*60)
            print("ОТПРАВКА ОДНОЙ ЗАПИСИ ИЗ БАЗЫ ДАННЫХ")
            print("="*60)
            print("Эта функция позволяет:")
            print("1. Просмотреть несколько записей из БД")
            print("2. Выбрать одну запись для отправки")
            print("3. Преобразовать данные в формат API")
            print("4. Отправить чек в Инитпро-Касса")
            print("5. Получить номер чека сразу после фискализации")
            print("="*60)
            
            confirm = input("Начать отправку одной записи? (y/n): ").strip().lower()
            if confirm == 'y':
                send_single_receipt_from_db()
            else:
                print("Операция отменена")
                
        elif choice == "4":
            print("\n" + "="*60)
            print("ЗАГРУЗКА НЕСКОЛЬКИХ ЧЕКОВ ИЗ БАЗЫ ДАННЫХ")
            print("="*60)
            print("ВАЖНО: Перед загрузкой убедитесь, что:")
            print("1. В COMPANY_CONFIG указаны реальные данные компании")
            print("2. База данных доступна через прокси")
            print("3. Таблица io_check_export существует")
            print("="*60)
            
            try:
                limit_input = input("Сколько чеков загрузить? (по умолчанию 5): ").strip()
                limit = int(limit_input) if limit_input else 5
                if limit <= 0 or limit > 100:
                    print("Лимит должен быть от 1 до 100. Используется значение по умолчанию (5)")
                    limit = 5
            except ValueError:
                print("Некорректное значение. Используется значение по умолчанию (5)")
                limit = 5
            
            confirm = input(f"Загрузить {limit} чеков из БД? (y/n): ").strip().lower()
            if confirm == 'y':
                process_receipts_from_db_v4(limit)
            else:
                print("Загрузка отменена")
                
        elif choice == "5":
            print("\n" + "="*60)
            print("БЫСТРАЯ ОТПРАВКА С ПОЛУЧЕНИЕМ НОМЕРА ЧЕКА")
            print("="*60)
            print("Эта функция позволяет:")
            print("1. Быстро создать тестовый чек")
            print("2. Отправить его в Инитпро-Касса")
            print("3. Получить номер чека сразу после фискализации")
            print("4. Идеально для тестирования и отладки")
            print("="*60)
            
            confirm = input("Начать быструю отправку? (y/n): ").strip().lower()
            if confirm == 'y':
                send_and_get_receipt_number()
            else:
                print("Операция отменена")
                
        elif choice == "6":
            print("\n" + "="*60)
            print("АВТОМАТИЧЕСКАЯ ЗАГРУЗКА ВСЕХ ЗАПИСЕЙ")
            print("="*60)
            print("ВАЖНО: Эта функция:")
            print("1. Загружает ВСЕ записи из таблицы io_check_export")
            print("2. Автоматически сохраняет номера чеков после каждой отправки")
            print("3. Работает полностью автоматически")
            print("4. Создает подробные логи и отчеты")
            print("5. Продолжает работу даже при ошибках")
            print("="*60)
            print("Процесс может занять много времени в зависимости от количества записей.")
            print("="*60)
            
            confirm = input("\nНачать автоматическую загрузку ВСЕХ записей? (y/n): ").strip().lower()
            if confirm == 'y':
                process_all_receipts_automatic()
            else:
                print("Операция отменена")
        
        elif choice == "7":
            analyze_advance_values()
            
        elif choice == "8":
            print("\n" + "="*60)
            print("ИНФОРМАЦИЯ О КОНФИГУРАЦИИ:")
            print("="*60)
            print(f"API Версия: {API_VERSION} (v4 - ФФД 1.05)")
            print(f"Текущий базовый URL: {INITPRO_API_BASE_URL}")
            print(f"Производственный URL: {INITPRO_API_BASE_URL_PRODUCTION}")
            print(f"Тестовый URL: {INITPRO_API_BASE_URL_TEST}")
            print(f"Логин API: {LOGIN}")
            print(f"Группа ККТ: {GROUP_CODE}")
            print(f"Прокси: {PROXY_HOST}:{PROXY_PORT}")
            print(f"SQL Сервер: {SQL_SERVER}:{SQL_PORT}")
            print(f"SQL Пользователь: {SQL_USERNAME}")
            print(f"Данные компании:")
            print(f"  Email: {COMPANY_CONFIG['email']}")
            print(f"  ИНН: {COMPANY_CONFIG['inn']}")
            print(f"  Сайт: {COMPANY_CONFIG['payment_address']}")
            print("="*60)
            print("НОВЫЕ ВОЗМОЖНОСТИ:")
            print("1. Автоматическое ожидание фискализации")
            print("2. Получение номера чека сразу после отправки")
            print("3. Улучшенное логирование и отчетность")
            print("4. Настройка времени ожидания")
            print("="*60)
            
        elif choice == "9":
            print("\nВыход из программы...")
            break
            
        else:
            print("Некорректный выбор")

if __name__ == "__main__":
    main()