import os
import json
import requests
import urllib3
import time
import threading
import signal
import sys
from datetime import datetime, timedelta
from typing import Dict, List, Any, Optional, Tuple, Set
from decimal import Decimal
import pymssql
import sqlite3
import atexit
import hashlib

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

# Настройки API Инитпро-Касса
INITPRO_API_BASE_URL_PRODUCTION = "https://kassa.initpro.ru/atl/api"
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

# Настройки программы
CHECK_INTERVAL_SECONDS = 300  # Интервал проверки БД в секундах (5 минут)
MAX_RETRIES = 3  # Максимальное количество повторов при ошибке
RETRY_DELAY = 30  # Задержка между повторами в секундах

# Пути для файлов
BASE_DIR = "/home/kuzminiv/cassaApiProg"
LOG_FILE = os.path.join(BASE_DIR, "logs", "initpro_service.log")
STATE_FILE = os.path.join(BASE_DIR, "data", "service_state.json")
SENT_RECEIPTS_DB = os.path.join(BASE_DIR, "data", "sent_receipts.db")
ERROR_LOG_FILE = os.path.join(BASE_DIR, "logs", "errors.log")

# ==============================================
# КЛАСС ДЛЯ РАБОТЫ С ЛОКАЛЬНОЙ БАЗОЙ ОТПРАВЛЕННЫХ ЧЕКОВ
# ==============================================

class SentReceiptsDatabase:
    """Локальная база данных для отслеживания отправленных чеков"""
    
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.connection = None
        self.init_database()
    
    def init_database(self):
        """Инициализация базы данных"""
        try:
            self.connection = sqlite3.connect(self.db_path)
            cursor = self.connection.cursor()
            
            # Таблица отправленных чеков
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS sent_receipts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    db_receipt_id INTEGER NOT NULL,          -- ID из основной БД
                    external_id TEXT NOT NULL UNIQUE,        -- Внешний ID
                    uuid TEXT,                               -- UUID от Инитпро
                    status TEXT,                             -- Статус обработки
                    sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    processed_at TIMESTAMP,
                    success BOOLEAN,
                    error_message TEXT,
                    retry_count INTEGER DEFAULT 0,
                    last_retry TIMESTAMP,
                    receipt_data_hash TEXT,                  -- Хэш данных чека для проверки изменений
                    fiscal_receipt_number TEXT,
                    fiscal_document_number TEXT,
                    fiscal_document_attribute TEXT,
                    fn_number TEXT,
                    ecr_registration_number TEXT
                )
            ''')
            
            # Таблица для хранения истории статусов
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS receipt_status_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    receipt_id INTEGER,
                    external_id TEXT,
                    status TEXT,
                    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    details TEXT,
                    FOREIGN KEY (receipt_id) REFERENCES sent_receipts (id)
                )
            ''')
            
            # Индексы для быстрого поиска
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_receipt_id ON sent_receipts(db_receipt_id)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_external_id ON sent_receipts(external_id)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_status ON sent_receipts(status)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_sent_at ON sent_receipts(sent_at)')
            
            self.connection.commit()
            log_message(f"База данных отправленных чеков инициализирована: {self.db_path}")
            
        except Exception as e:
            log_message(f"Ошибка инициализации базы данных: {e}")
            raise
    
    def is_receipt_sent(self, db_receipt_id: int) -> bool:
        """Проверяет, был ли уже отправлен чек с данным ID"""
        try:
            cursor = self.connection.cursor()
            cursor.execute(
                "SELECT COUNT(*) FROM sent_receipts WHERE db_receipt_id = ? AND success = 1",
                (db_receipt_id,)
            )
            count = cursor.fetchone()[0]
            return count > 0
        except Exception as e:
            log_message(f"Ошибка проверки отправленного чека: {e}")
            return False
    
    def get_receipt_hash(self, receipt_data: Dict) -> str:
        """Создает хэш данных чека для обнаружения изменений"""
        # Создаем строку из ключевых полей для хэширования
        hash_string = f"{receipt_data.get('id')}_{receipt_data.get('pay_id')}_{receipt_data.get('snds')}_{receipt_data.get('date_doc')}"
        return hashlib.md5(hash_string.encode()).hexdigest()
    
    def add_sent_receipt(self, db_receipt_id: int, external_id: str, receipt_data: Dict, 
                         success: bool = False, uuid: str = None, error: str = None) -> int:
        """Добавляет запись об отправленном чеке"""
        try:
            cursor = self.connection.cursor()
            receipt_hash = self.get_receipt_hash(receipt_data)
            
            cursor.execute('''
                INSERT INTO sent_receipts 
                (db_receipt_id, external_id, uuid, status, success, error_message, receipt_data_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (
                db_receipt_id,
                external_id,
                uuid,
                'wait' if success and uuid else 'error',
                success,
                error,
                receipt_hash
            ))
            
            record_id = cursor.lastrowid
            self.connection.commit()
            
            # Добавляем запись в историю статусов
            if record_id:
                self.add_status_history(record_id, external_id, 
                                      'wait' if success and uuid else 'error', 
                                      error or 'Чек отправлен в API')
            
            return record_id
        except Exception as e:
            log_message(f"Ошибка добавления отправленного чека: {e}")
            return -1
    
    def update_receipt_status(self, external_id: str, status: str, 
                            fiscal_data: Dict = None, error: str = None):
        """Обновляет статус чека"""
        try:
            cursor = self.connection.cursor()
            
            update_fields = ["status = ?", "processed_at = datetime('now')"]
            params = [status]
            
            if fiscal_data:
                update_fields.append("fiscal_receipt_number = ?")
                update_fields.append("fiscal_document_number = ?")
                update_fields.append("fiscal_document_attribute = ?")
                update_fields.append("fn_number = ?")
                update_fields.append("ecr_registration_number = ?")
                params.extend([
                    fiscal_data.get('fiscal_receipt_number'),
                    fiscal_data.get('fiscal_document_number'),
                    fiscal_data.get('fiscal_document_attribute'),
                    fiscal_data.get('fn_number'),
                    fiscal_data.get('ecr_registration_number')
                ])
            
            if status == 'done':
                update_fields.append("success = 1")
            elif status == 'fail':
                update_fields.append("success = 0")
                if error:
                    update_fields.append("error_message = ?")
                    params.append(error)
            
            query = f"UPDATE sent_receipts SET {', '.join(update_fields)} WHERE external_id = ?"
            params.append(external_id)
            
            cursor.execute(query, params)
            self.connection.commit()
            
            # Добавляем запись в историю статусов
            receipt_id = self.get_receipt_id_by_external_id(external_id)
            if receipt_id:
                self.add_status_history(receipt_id, external_id, status, 
                                      error or f"Статус обновлен: {status}")
            
        except Exception as e:
            log_message(f"Ошибка обновления статуса чека: {e}")
    
    def get_receipt_id_by_external_id(self, external_id: str) -> Optional[int]:
        """Получает ID записи по external_id"""
        try:
            cursor = self.connection.cursor()
            cursor.execute("SELECT id FROM sent_receipts WHERE external_id = ?", (external_id,))
            result = cursor.fetchone()
            return result[0] if result else None
        except Exception as e:
            log_message(f"Ошибка получения ID чека: {e}")
            return None
    
    def add_status_history(self, receipt_id: int, external_id: str, status: str, details: str):
        """Добавляет запись в историю статусов"""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                INSERT INTO receipt_status_history (receipt_id, external_id, status, details)
                VALUES (?, ?, ?, ?)
            ''', (receipt_id, external_id, status, details))
            self.connection.commit()
        except Exception as e:
            log_message(f"Ошибка добавления истории статуса: {e}")
    
    def increment_retry_count(self, external_id: str):
        """Увеличивает счетчик попыток повторной отправки"""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                UPDATE sent_receipts 
                SET retry_count = retry_count + 1, last_retry = datetime('now')
                WHERE external_id = ?
            ''', (external_id,))
            self.connection.commit()
        except Exception as e:
            log_message(f"Ошибка обновления счетчика попыток: {e}")
    
    def get_receipts_for_retry(self, max_retries: int = MAX_RETRIES) -> List[Dict]:
        """Получает чеки для повторной отправки"""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT sr.id, sr.db_receipt_id, sr.external_id, sr.retry_count, sr.error_message
                FROM sent_receipts sr
                WHERE sr.success = 0 
                  AND sr.retry_count < ?
                  AND (sr.last_retry IS NULL OR 
                       datetime(sr.last_retry) < datetime('now', '-30 minutes'))
                ORDER BY sr.sent_at
                LIMIT 10
            ''', (max_retries,))
            
            columns = [desc[0] for desc in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        except Exception as e:
            log_message(f"Ошибка получения чеков для повтора: {e}")
            return []
    
    def get_statistics(self) -> Dict:
        """Получает статистику по отправленным чекам"""
        try:
            cursor = self.connection.cursor()
            
            stats = {}
            
            # Общее количество
            cursor.execute("SELECT COUNT(*) FROM sent_receipts")
            stats['total'] = cursor.fetchone()[0]
            
            # Успешные
            cursor.execute("SELECT COUNT(*) FROM sent_receipts WHERE success = 1")
            stats['successful'] = cursor.fetchone()[0]
            
            # Ошибки
            cursor.execute("SELECT COUNT(*) FROM sent_receipts WHERE success = 0")
            stats['failed'] = cursor.fetchone()[0]
            
            # В ожидании
            cursor.execute("SELECT COUNT(*) FROM sent_receipts WHERE status = 'wait'")
            stats['waiting'] = cursor.fetchone()[0]
            
            # Требуют повторной отправки
            cursor.execute(f"SELECT COUNT(*) FROM sent_receipts WHERE success = 0 AND retry_count < {MAX_RETRIES}")
            stats['need_retry'] = cursor.fetchone()[0]
            
            # Последние 24 часа
            cursor.execute("SELECT COUNT(*) FROM sent_receipts WHERE datetime(sent_at) > datetime('now', '-1 day')")
            stats['last_24h'] = cursor.fetchone()[0]
            
            return stats
            
        except Exception as e:
            log_message(f"Ошибка получения статистики: {e}")
            return {}
    
    def close(self):
        """Закрывает соединение с базой данных"""
        if self.connection:
            self.connection.close()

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
        
    def setup_proxy(self):
        """Настраиваем прокси для системы"""
        os.environ['HTTP_PROXY'] = PROXY_URL
        os.environ['HTTPS_PROXY'] = PROXY_URL
        os.environ['NO_PROXY'] = 'localhost,127.0.0.1'
    
    def get_auth_token(self, force_renew: bool = False, method: str = "GET") -> Optional[str]:
        """Получение авторизационного токена"""
        if not force_renew and self.token and self.token_expiry:
            if datetime.now() < self.token_expiry:
                return self.token
        
        try:
            if method.upper() == "GET":
                url = f"{self.base_url}/getToken?login={self.login}&pass={self.password}"
                response = requests.get(
                    url,
                    proxies={"http": PROXY_URL, "https": PROXY_URL},
                    verify=False,
                    timeout=30
                )
            else:
                url = f"{self.base_url}/getToken"
                headers = {"Content-Type": "application/json; charset=utf-8"}
                payload = {"login": self.login, "pass": self.password}
                response = requests.post(
                    url,
                    json=payload,
                    headers=headers,
                    proxies={"http": PROXY_URL, "https": PROXY_URL},
                    verify=False,
                    timeout=30
                )
            
            if response.status_code == 200:
                data = response.json()
                if data.get("error") is None:
                    self.token = data.get("token")
                    self.token_expiry = datetime.now() + timedelta(hours=24)
                    log_message(f"Токен получен успешно. Действует до: {self.token_expiry}")
                    return self.token
                else:
                    error_text = data.get('error', {}).get('text', 'Неизвестная ошибка')
                    log_message(f"Ошибка получения токена: {error_text}")
            else:
                log_message(f"Ошибка HTTP {response.status_code} при получении токена")
                
        except Exception as e:
            log_message(f"Ошибка при получении токена: {e}")
            
        return None
    
    def register_receipt(self, receipt_data: Dict, operation: str = "sell") -> Tuple[bool, Dict]:
        """Регистрация чека в ККТ"""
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
            log_message(f"Отправка чека {receipt_data.get('external_id')} в Инитпро-Касса")
            
            response = requests.post(
                url,
                json=receipt_data,
                headers=headers,
                proxies={"http": PROXY_URL, "https": PROXY_URL},
                verify=False,
                timeout=60
            )
            
            result = response.json() if response.text else {}
            
            if response.status_code in [200, 201]:
                log_message(f"Чек {receipt_data.get('external_id')} принят. UUID: {result.get('uuid')}")
                return True, result
            else:
                error_msg = result.get('error', {}).get('text', str(result))
                log_message(f"Ошибка регистрации чека {receipt_data.get('external_id')}: {error_msg}")
                return False, result
                
        except Exception as e:
            error_msg = str(e)
            log_message(f"Ошибка при регистрации чека {receipt_data.get('external_id')}: {error_msg}")
            return False, {"error": error_msg}
    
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
            log_message(f"Ошибка при получении статуса чека {uuid}: {e}")
            return False, {"error": str(e)}

# ==============================================
# КЛАСС ДЛЯ РАБОТЫ С БАЗОЙ ДАННЫХ SQL SERVER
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
            log_message(f"Ошибка подключения к SQL Server: {e}")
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
                log_message(f"Проверяем базу данных: {db_name}...")
                test_conn = self.get_connection(db_name)
                if not test_conn:
                    continue
                
                try:
                    cursor_test = test_conn.cursor()
                    cursor_test.execute("""
                    SELECT TABLE_NAME 
                    FROM INFORMATION_SCHEMA.TABLES 
                    WHERE TABLE_NAME = 'io_check_export' 
                      AND TABLE_TYPE = 'BASE TABLE'
                    """)
                    
                    table_exists = cursor_test.fetchone()
                    if table_exists:
                        log_message(f"Найдена таблица io_check_export в БД: {db_name}")
                        self.database_name = db_name
                        return db_name
                        
                except pymssql.Error:
                    continue
                finally:
                    test_conn.close()
                    
        except pymssql.Error as e:
            log_message(f"Ошибка поиска БД: {e}")
        finally:
            conn.close()
    
        log_message("Таблица io_check_export не найдена ни в одной базе данных")
        return None
    
    def get_new_receipts(self, last_processed_id: int = 0, limit: int = 50) -> List[Dict]:
        """Получаем новые чеки из таблицы io_check_export"""
        if not self.database_name:
            if not self.find_correct_database():
                return []
        
        conn = self.get_connection()
        if not conn:
            return []
        
        try:
            cursor = conn.cursor()
            
            query = """
            SELECT TOP (%s)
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
            WHERE id > %s
            ORDER BY id
            """
            
            cursor.execute(query, (limit, last_processed_id))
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
            
            log_message(f"Получено новых записей: {len(receipts)} (после ID: {last_processed_id})")
            return receipts
            
        except pymssql.Error as e:
            log_message(f"Ошибка выполнения запроса: {e}")
            return []
        finally:
            conn.close()
    
    def get_last_receipt_id(self) -> int:
        """Получает последний ID из таблицы"""
        if not self.database_name:
            if not self.find_correct_database():
                return 0
        
        conn = self.get_connection()
        if not conn:
            return 0
        
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT MAX(id) as max_id FROM io_check_export")
            result = cursor.fetchone()
            return result['max_id'] if result and result['max_id'] else 0
        except pymssql.Error as e:
            log_message(f"Ошибка получения последнего ID: {e}")
            return 0
        finally:
            conn.close()

# ==============================================
# ПРЕОБРАЗОВАТЕЛИ ДАННЫХ
# ==============================================

class ReceiptConverter:
    """Класс для преобразования данных из БД в формат API Инитпро-Касса"""
    
    @staticmethod
    def should_skip_receipt(receipt_data: Dict) -> Tuple[bool, str]:
        """Проверяет, нужно ли пропустить чек"""
        advance_value = receipt_data.get('advance')
        
        if advance_value is None:
            return True, "Значение advance отсутствует"
            
        if not isinstance(advance_value, (int, float)):
            return True, f"Некорректный тип значения advance: {type(advance_value)}"
            
        return False, ""
    
    @staticmethod
    def convert_db_to_api_v4(receipt_data: Dict, operation: str = "sell") -> Dict:
        """Преобразует данные из таблицы io_check_export в формат для API Инитпро-Касса v4"""
        # 1. Определение НДС
        vat_percent = receipt_data.get("v_nds", 22)
        vat_sum = float(receipt_data.get("bnds", 0))
        
        if vat_percent == 20:
            vat_type = "vat20"
        elif vat_percent == 10:
            vat_type = "vat10"
        elif vat_percent == 0:
            vat_type = "vat0"
            vat_sum = 0.0
        elif vat_percent == 5:
            vat_type = "vat5"
        elif vat_percent == 7:
            vat_type = "vat7"
        elif vat_percent == 22:
            vat_type = "vat22"
        else:
            vat_type = "none"
            vat_sum = 0.0
        
        # 2. Определение системы налогообложения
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
        
        # 3. Внешний идентификатор
        pay_id = str(receipt_data.get('pay_id', '')).strip()
        if not pay_id:
            pay_id = str(receipt_data.get('id', ''))
        
        timestamp_suffix = datetime.now().strftime('%Y%m%d%H%M%S')
        external_id = f"{pay_id}_{timestamp_suffix}"[:128]
        
        # 4. Обработка даты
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
        
        # 5. Определение типа оплаты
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
        
        # 6. Определение предмета расчета
        if advance_value == 1:
            payment_object = "payment"
        else:
            payment_object = "commodity"
        
        # 7. Данные клиента
        client_email = receipt_data.get("email", "").strip()
        if not client_email:
            client_email = "none"
        
        client_name = receipt_data.get("name_cl", "").strip()
        if not client_name:
            client_name = "Покупатель"
        
        # 8. Определение названия товара/услуги
        if advance_value == 1:
            item_name = "Авансовый платеж"
        else:
            num_doc = receipt_data.get("num_doc", "")
            if num_doc:
                item_name = f"Товар/услуга по документу {num_doc}"
            else:
                item_name = "Товар/услуга"
        
        # 9. Финансовые данные
        total_sum = float(receipt_data.get("snds", 0))
        price_per_unit = total_sum
        
        # 10. Конфигурация компании
        company_config = {
            "email": COMPANY_CONFIG["email"],
            "inn": COMPANY_CONFIG["inn"],
            "payment_address": COMPANY_CONFIG["payment_address"],
            "sno": sno_type
        }
        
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
                    "email": company_config["email"],
                    "sno": company_config["sno"],
                    "inn": company_config["inn"],
                    "payment_address": company_config["payment_address"]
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
                            "sum": vat_sum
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
        
        # 12. Дополнительные поля (опционально)
        num_doc = receipt_data.get("num_doc", "")
        if num_doc:
            api_data["receipt"]["additional_user_props"] = {
                "name": "Номер документа",
                "value": str(num_doc)[:256]
            }
        
        return api_data

# ==============================================
# СЕРВИС ДЛЯ ФОНОВОЙ ОБРАБОТКИ
# ==============================================

class InitproKassaService:
    """Основной сервис для фоновой обработки чеков"""
    
    def __init__(self):
        self.running = False
        self.last_processed_id = 0
        self.service_state = {}
        self.sent_receipts_db = None
        self.db_manager = None
        self.api = None
        self.converter = ReceiptConverter()
        self.check_timer = None
        
    def setup_directories(self):
        """Создаем необходимые директории"""
        directories = [
            BASE_DIR,
            os.path.join(BASE_DIR, "logs"),
            os.path.join(BASE_DIR, "data"),
            os.path.join(BASE_DIR, "results")
        ]
        
        for directory in directories:
            if not os.path.exists(directory):
                os.makedirs(directory)
                log_message(f"Создана директория: {directory}")
    
    def load_service_state(self):
        """Загружает состояние сервиса из файла"""
        try:
            if os.path.exists(STATE_FILE):
                with open(STATE_FILE, 'r', encoding='utf-8') as f:
                    self.service_state = json.load(f)
                    self.last_processed_id = self.service_state.get('last_processed_id', 0)
                    log_message(f"Состояние сервиса загружено. Последний ID: {self.last_processed_id}")
            else:
                log_message("Файл состояния не найден. Начинаем с начала.")
        except Exception as e:
            log_message(f"Ошибка загрузки состояния сервиса: {e}")
    
    def save_service_state(self):
        """Сохраняет состояние сервиса в файл"""
        try:
            self.service_state['last_processed_id'] = self.last_processed_id
            self.service_state['last_update'] = datetime.now().isoformat()
            
            with open(STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(self.service_state, f, ensure_ascii=False, indent=2)
        except Exception as e:
            log_message(f"Ошибка сохранения состояния сервиса: {e}")
    
    def initialize_services(self):
        """Инициализация всех необходимых сервисов"""
        log_message("Инициализация сервисов...")
        
        # Настройка прокси
        os.environ['HTTP_PROXY'] = PROXY_URL
        os.environ['HTTPS_PROXY'] = PROXY_URL
        
        # Инициализация базы данных отправленных чеков
        self.sent_receipts_db = SentReceiptsDatabase(SENT_RECEIPTS_DB)
        
        # Инициализация менеджера основной БД
        self.db_manager = DatabaseManager()
        self.db_manager.setup_proxy()
        
        # Поиск основной БД
        db_name = self.db_manager.find_correct_database()
        if not db_name:
            log_message("Не удалось найти основную базу данных. Сервис будет перезапущен через 5 минут.")
            return False
        
        # Инициализация API
        self.api = InitproKassaAPI(
            login=LOGIN,
            password=PASSWORD,
            group_code=GROUP_CODE,
            api_version=API_VERSION
        )
        self.api.setup_proxy()
        
        # Получение токена
        token = self.api.get_auth_token(method="GET")
        if not token:
            token = self.api.get_auth_token(method="POST")
        
        if not token:
            log_message("Не удалось получить токен API. Проверьте учетные данные.")
            return False
        
        # Получение последнего ID из БД для начальной точки
        current_last_id = self.db_manager.get_last_receipt_id()
        if current_last_id > self.last_processed_id:
            self.last_processed_id = current_last_id
            log_message(f"Установлен начальный ID: {self.last_processed_id}")
        
        log_message("Сервисы успешно инициализированы")
        return True
    
    def check_new_receipts(self):
        """Проверяет новые записи в БД и отправляет их в API"""
        try:
            log_message(f"Проверка новых записей (после ID: {self.last_processed_id})...")
            
            # Получаем новые записи
            new_receipts = self.db_manager.get_new_receipts(
                last_processed_id=self.last_processed_id,
                limit=100
            )
            
            if not new_receipts:
                log_message("Новых записей не найдено")
                return
            
            log_message(f"Найдено новых записей: {len(new_receipts)}")
            
            processed_count = 0
            skipped_count = 0
            error_count = 0
            
            for receipt_data in new_receipts:
                db_receipt_id = receipt_data.get('id', 0)
                
                # Проверяем, не был ли уже отправлен этот чек
                if self.sent_receipts_db.is_receipt_sent(db_receipt_id):
                    log_message(f"Чек ID {db_receipt_id} уже был отправлен ранее. Пропускаем.")
                    skipped_count += 1
                    continue
                
                # Проверяем, можно ли обработать чек
                skip, reason = self.converter.should_skip_receipt(receipt_data)
                if skip:
                    log_message(f"Пропуск чека ID {db_receipt_id}: {reason}")
                    skipped_count += 1
                    continue
                
                # Преобразуем данные для API
                api_receipt = self.converter.convert_db_to_api_v4(receipt_data)
                
                # Отправляем в API
                success, result = self.api.register_receipt(api_receipt, operation="sell")
                
                # Сохраняем в локальную БД
                external_id = api_receipt.get('external_id')
                uuid = result.get('uuid') if success else None
                error_msg = str(result.get('error', {}).get('text', '')) if not success else None
                
                record_id = self.sent_receipts_db.add_sent_receipt(
                    db_receipt_id=db_receipt_id,
                    external_id=external_id,
                    receipt_data=receipt_data,
                    success=success,
                    uuid=uuid,
                    error=error_msg
                )
                
                if success and uuid:
                    processed_count += 1
                    log_message(f"Чек ID {db_receipt_id} отправлен. UUID: {uuid}")
                    
                    # Проверяем статус через несколько секунд
                    time.sleep(2)
                    self.check_receipt_status(external_id, uuid)
                else:
                    error_count += 1
                    log_message(f"Ошибка отправки чека ID {db_receipt_id}: {error_msg}")
                
                # Обновляем последний обработанный ID
                if db_receipt_id > self.last_processed_id:
                    self.last_processed_id = db_receipt_id
                
                # Небольшая пауза между отправками
                time.sleep(0.5)
            
            # Сохраняем состояние
            self.save_service_state()
            
            log_message(f"Обработка завершена. Обработано: {processed_count}, "
                       f"Пропущено: {skipped_count}, Ошибки: {error_count}")
            
            # Показываем статистику
            self.show_statistics()
            
        except Exception as e:
            log_message(f"Ошибка при проверке новых записей: {e}")
    
    def check_receipt_status(self, external_id: str, uuid: str):
        """Проверяет статус обработки чека"""
        try:
            success, result = self.api.get_receipt_status(uuid)
            
            if success:
                status = result.get('status')
                payload = result.get('payload', {})
                
                if status == 'done':
                    # Чек успешно обработан
                    self.sent_receipts_db.update_receipt_status(
                        external_id=external_id,
                        status='done',
                        fiscal_data=payload
                    )
                    log_message(f"Чек {external_id} успешно обработан. ФД №{payload.get('fiscal_document_number')}")
                    
                elif status == 'fail':
                    # Ошибка обработки
                    error = result.get('error', {})
                    error_msg = error.get('text', 'Неизвестная ошибка')
                    self.sent_receipts_db.update_receipt_status(
                        external_id=external_id,
                        status='fail',
                        error=error_msg
                    )
                    log_message(f"Чек {external_id} не обработан: {error_msg}")
                
                elif status == 'wait':
                    # Чек еще обрабатывается
                    log_message(f"Чек {external_id} все еще обрабатывается")
            
        except Exception as e:
            log_message(f"Ошибка при проверке статуса чека {external_id}: {e}")
    
    def check_pending_receipts(self):
        """Проверяет статусы чеков, которые находятся в обработке"""
        try:
            log_message("Проверка статусов ожидающих чеков...")
            
            # Получаем все чеки со статусом 'wait'
            conn = self.sent_receipts_db.connection
            if not conn:
                return
            
            cursor = conn.cursor()
            cursor.execute("""
                SELECT external_id, uuid 
                FROM sent_receipts 
                WHERE status = 'wait' 
                  AND datetime(sent_at) > datetime('now', '-1 day')
                LIMIT 20
            """)
            
            pending_receipts = cursor.fetchall()
            
            if not pending_receipts:
                return
            
            log_message(f"Найдено {len(pending_receipts)} чеков в статусе ожидания")
            
            for receipt in pending_receipts:
                external_id = receipt[0]
                uuid = receipt[1]
                
                if uuid:
                    self.check_receipt_status(external_id, uuid)
                    time.sleep(1)  # Пауза между запросами
            
        except Exception as e:
            log_message(f"Ошибка при проверке ожидающих чеков: {e}")
    
    def retry_failed_receipts(self):
        """Повторная отправка чеков, которые завершились с ошибкой"""
        try:
            log_message("Проверка чеков для повторной отправки...")
            
            failed_receipts = self.sent_receipts_db.get_receipts_for_retry()
            
            if not failed_receipts:
                log_message("Нет чеков для повторной отправки")
                return
            
            log_message(f"Найдено чеков для повторной отправки: {len(failed_receipts)}")
            
            retry_count = 0
            success_count = 0
            
            for receipt in failed_receipts:
                receipt_id = receipt['db_receipt_id']
                external_id = receipt['external_id']
                
                log_message(f"Повторная отправка чека ID {receipt_id} (external_id: {external_id})")
                
                # Здесь нужно получить оригинальные данные из основной БД
                # и отправить их заново
                # Временная заглушка - просто увеличиваем счетчик попыток
                self.sent_receipts_db.increment_retry_count(external_id)
                retry_count += 1
            
            log_message(f"Повторная отправка: обработано {retry_count} чеков")
            
        except Exception as e:
            log_message(f"Ошибка при повторной отправке чеков: {e}")
    
    def show_statistics(self):
        """Показывает статистику работы"""
        try:
            stats = self.sent_receipts_db.get_statistics()
            
            log_message("\n" + "="*60)
            log_message("СТАТИСТИКА РАБОТЫ СЕРВИСА")
            log_message("="*60)
            log_message(f"Всего отправлено чеков: {stats.get('total', 0)}")
            log_message(f"Успешно обработано: {stats.get('successful', 0)}")
            log_message(f"С ошибками: {stats.get('failed', 0)}")
            log_message(f"В ожидании обработки: {stats.get('waiting', 0)}")
            log_message(f"Требуют повторной отправки: {stats.get('need_retry', 0)}")
            log_message(f"Отправлено за последние 24 часа: {stats.get('last_24h', 0)}")
            log_message(f"Последний обработанный ID: {self.last_processed_id}")
            log_message("="*60 + "\n")
            
        except Exception as e:
            log_message(f"Ошибка при получении статистики: {e}")
    
    def run_cycle(self):
        """Выполняет один цикл работы сервиса"""
        try:
            log_message(f"\n{'='*60}")
            log_message(f"Запуск цикла проверки: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
            log_message('='*60)
            
            # 1. Проверяем новые записи в основной БД
            self.check_new_receipts()
            
            # 2. Проверяем статусы ожидающих чеков
            self.check_pending_receipts()
            
            # 3. Пробуем повторно отправить чек с ошибками
            self.retry_failed_receipts()
            
            # 4. Показываем статистику
            self.show_statistics()
            
            log_message(f"Цикл проверки завершен в {datetime.now().strftime('%H:%M:%S')}")
            
        except Exception as e:
            log_message(f"Критическая ошибка в цикле проверки: {e}")
            import traceback
            traceback.print_exc()
        
        # Планируем следующий запуск
        if self.running:
            self.schedule_next_check()
    
    def schedule_next_check(self):
        """Планирует следующую проверку"""
        if self.check_timer:
            self.check_timer.cancel()
        
        self.check_timer = threading.Timer(CHECK_INTERVAL_SECONDS, self.run_cycle)
        self.check_timer.daemon = True
        self.check_timer.start()
        
        next_check = datetime.now() + timedelta(seconds=CHECK_INTERVAL_SECONDS)
        log_message(f"Следующая проверка запланирована на: {next_check.strftime('%H:%M:%S')}")
    
    def run(self):
        """Запускает основной цикл работы сервиса"""
        log_message("Запуск сервиса Инитпро-Касса...")
        
        # Создаем необходимые директории
        self.setup_directories()
        
        # Загружаем состояние
        self.load_service_state()
        
        # Инициализируем сервисы
        if not self.initialize_services():
            log_message("Не удалось инициализировать сервисы. Повтор через 5 минут.")
            # Запланируем повторную попытку через 5 минут
            time.sleep(300)
            self.run()
            return
        
        self.running = True
        
        # Устанавливаем обработчик сигналов для корректного завершения
        signal.signal(signal.SIGINT, self.signal_handler)
        signal.signal(signal.SIGTERM, self.signal_handler)
        
        log_message(f"Сервис запущен. Проверка каждые {CHECK_INTERVAL_SECONDS // 60} минут.")
        log_message("Для остановки нажмите Ctrl+C")
        
        # Первый запуск сразу
        self.run_cycle()
        
        # Основной цикл ожидания
        try:
            while self.running:
                time.sleep(1)
        except KeyboardInterrupt:
            log_message("Получен сигнал прерывания")
        except Exception as e:
            log_message(f"Ошибка в основном цикле: {e}")
        
        self.shutdown()
    
    def signal_handler(self, signum, frame):
        """Обработчик сигналов для корректного завершения"""
        log_message(f"Получен сигнал {signum}. Завершение работы...")
        self.running = False
        
        # Отменяем таймер
        if self.check_timer:
            self.check_timer.cancel()
    
    def shutdown(self):
        """Корректное завершение работы сервиса"""
        log_message("Завершение работы сервиса...")
        
        # Отменяем таймер
        if self.check_timer:
            self.check_timer.cancel()
        
        # Сохраняем состояние
        self.save_service_state()
        
        # Закрываем соединения
        if self.sent_receipts_db:
            self.sent_receipts_db.close()
        
        log_message("Сервис остановлен")

# ==============================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ==============================================

def log_message(message: str):
    """Запись сообщений в лог-файл"""
    log_dir = os.path.dirname(LOG_FILE)
    if not os.path.exists(log_dir):
        os.makedirs(log_dir)
    
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log_entry = f"[{timestamp}] {message}\n"
    
    # Вывод в консоль
    print(log_entry.strip())
    
    # Запись в лог-файл
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(log_entry)
    except Exception as e:
        print(f"Ошибка записи в лог-файл: {e}")

def log_error(error_message: str, details: str = ""):
    """Запись ошибок в отдельный лог-файл"""
    try:
        log_dir = os.path.dirname(ERROR_LOG_FILE)
        if not os.path.exists(log_dir):
            os.makedirs(log_dir)
        
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_entry = f"[{timestamp}] {error_message}\n"
        if details:
            log_entry += f"Детали: {details}\n"
        log_entry += "-" * 80 + "\n"
        
        with open(ERROR_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(log_entry)
    except Exception as e:
        print(f"Ошибка записи в лог ошибок: {e}")

# ==============================================
# ГЛАВНАЯ ПРОГРАММА
# ==============================================

def main():
    """Главная функция программы"""
    print("="*60)
    print("СЕРВИС ЗАГРУЗКИ ЧЕКОВ В ИНИТПРО-КАССА")
    print("Версия: 2.1.2 (Автоматический режим)")
    print("="*60)
    print(f"Базовая директория: {BASE_DIR}")
    print(f"Интервал проверки: {CHECK_INTERVAL_SECONDS // 60} минут")
    print(f"API версия: {API_VERSION}")
    print(f"Группа ККТ: {GROUP_CODE}")
    print("="*60)
    print("Сервис запускается в автоматическом режиме.")
    print("Для остановки нажмите Ctrl+C")
    print("="*60)
    
    # Создаем и запускаем сервис
    service = InitproKassaService()
    
    # Регистрием функцию завершения
    atexit.register(lambda: service.shutdown())
    
    # Запускаем основной цикл
    service.run()

if __name__ == "__main__":
    main()