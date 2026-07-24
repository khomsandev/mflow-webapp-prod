from typing import List
import os
import oracledb
import psycopg2
from dotenv import load_dotenv


from reconcile_queries import CHANNEL_SQL_MAP

# โหลด .env ที่อยู่ระดับโฟลเดอร์โปรเจกต์ (สมมติว่า .env อยู่ข้างนอกโฟลเดอร์ backend)
load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), "../.env"))

# ฟังก์ชันเชื่อมต่อ Oracle
def get_connection():
    # พิมพ์ค่า env เพื่อเช็คว่าถูกโหลดจริงไหม
    # print("USER:", os.getenv("ORA_USER"))
    # print("PASSWORD:", os.getenv("ORA_PASSWORD"))
    # print("DSN:", os.getenv("ORA_DSN"))

    return oracledb.connect(
        user=os.getenv("ORA_USER"),
        password=os.getenv("ORA_PASSWORD"),
        dsn=os.getenv("ORA_DSN")
    )

# ฟังก์ชันเชื่อมต่อ PostgreSQL
def get_pg_connection():
    return psycopg2.connect(
        host=os.getenv("PG_HOST"),
        database=os.getenv("PG_DATABASE"),
        user=os.getenv("PG_USER"),
        password=os.getenv("PG_PASSWORD"),
        port=os.getenv("PG_PORT", 5432)
    )

# ✅ ฟังก์ชันตรวจสอบการชำระเงิน
def get_db_data_by_ref_and_date(ref, date_str):
    conn = get_connection()
    cursor = conn.cursor()

    query = """
        SELECT bi.ISSUE_DATE, bi.DUE_DATE, ord.ENTRY_TXN_DATE, ord.EXIT_TXN_DATE, 
            ord.VEHICLE_PLATE1, ord.VEHICLE_PLATE2, MAP2.PROVINCE_NAME_TH ,ord.VEHICLE_PROVINCE_CODE,  
            ord.TRANSACTION_ID, ord.TRIP_ID, ord.PAYMENT_CONDITION, ord.PAYMENT_CHANNEL,
            bi.INVOICE_TYPE, bi.TOLL_FARE, bi.PAY_REF_NO, bi.STATUS_CURRENT AS inv_current_status, bi.STATUS_PAYMENT AS inv_payment_status,
            pc.PAY_REF_NO AS pay_ref_no_log, pc.STATUS_CONFIG AS status_log, pc.ORDER_PAYMENT_DATE AS payment_date_log, 
            bi.PAY_METHOD, bi.PAYMENT_DATE, bi.DISPUTE_STATUS, ord.TOLLING_ACCOUNT_ID, ord.CUSTOMER_ID,
            pc.ORDER_NO, pc.INVOICE_NO, pc.TYPE_ORDER_PAYMENT, pc.PAYMENT_DATE
        FROM BILLING_SERVICE.BILL_ORDER ord
        LEFT JOIN BILLING_SERVICE.BILL_INVOICE bi ON bi.ORDER_NO = ord.ORDER_NO
        LEFT JOIN BILLING_SERVICE.BILL_ORDER_PAYMENT_CONFIG pc ON bi.INVOICE_NO = pc.invoice_no
        LEFT JOIN MASTER_SERVICE.MAS_ADDR_PROVINCE map2 ON map2.PROVINCE_CODE = ord.VEHICLE_PROVINCE_CODE 
        WHERE 1=1
        AND ord.delete_flag = 0
        AND bi.DELETE_FLAG = 0 
        AND pc.PAY_REF_NO = :pay_ref_no
        AND TRUNC(pc.PAYMENT_DATE) = TO_DATE(:pay_date, 'YYYY-MM-DD')
        ORDER BY ord.CUSTOMER_ID, ord.TOLLING_ACCOUNT_ID, ord.ENTRY_TXN_DATE DESC
        """
    cursor.execute(query, {"pay_ref_no": ref, "pay_date": date_str})
    rows = cursor.fetchall()
    columns = [col[0].lower() for col in cursor.description]
    return [dict(zip(columns, row)) for row in rows]

# ✅ ฟังก์ชันค้นหา Car Balance
def get_car_balance_by_customer_id(customer_id):
    conn = get_connection()
    cursor = conn.cursor()

    query = """
        SELECT  cb.BUSINESS_NAME "company_name"
        , TO_CHAR(TRUNC(NVL(cvs.RECORD_DATE, cvs.CREATE_DATE)),'DD/MM/YYYY') "date_create"
        , TO_CHAR(NVL(cvs.RECORD_DATE, cvs.CREATE_DATE), 'HH24:MI:SS') "time_create"
        , vlp.PLATE_1 "plate1" 
        , vlp.PLATE_2 "plate2"
        , vlp.PROVINCE_TEXT "province"
        , CASE WHEN cvs.STATUS_ACTIVE = 'APPROVED' AND cvs.DELETE_FLAG = 0 THEN 'ACTIVE' ELSE 'INACTIVE' END "status"
        FROM CUSTOMER_SERVICE.CUST_CUSTOMER cc 
        INNER JOIN CUSTOMER_SERVICE.CUST_BUSINESS cb ON cc.BUSINESS_ID = cb.BUSINESS_ID AND cb.DELETE_FLAG = 0
        CROSS APPLY (
            SELECT v.RECORD_DATE, v.CREATE_DATE, v.PLATE_ID, v.VEHICLE_TYPE, v.STATUS_ACTIVE, v.DELETE_FLAG, v.ID
            FROM (
                SELECT v.RECORD_DATE, v.CREATE_DATE, v.PLATE_ID, v.VEHICLE_TYPE, v.STATUS_ACTIVE, v.DELETE_FLAG, v.ID,
                    ROW_NUMBER() OVER (PARTITION BY v.PLATE_ID ORDER BY NVL(v.RECORD_DATE, v.CREATE_DATE) DESC) AS rn
                FROM CUSTOMER_SERVICE.CUST_VEHICLE v 
                WHERE v.DELETE_FLAG = 0
                AND v.CUSTOMER_ID = cc.CUSTOMER_ID
            ) v
            WHERE v.rn = 1
        ) cvs
        INNER JOIN VEHICLE_SERVICE.VEH_LIC_PLATE vlp ON cvs.PLATE_ID = vlp.PLATE_ID AND vlp.DELETE_FLAG = 0
        LEFT JOIN MASTER_SERVICE.MAS_VEHICLE_TYPE m ON m.DELETE_FLAG = 0 AND m.CODE_VEHICLE_TYPE = cvs.VEHICLE_TYPE
        WHERE cc.DELETE_FLAG = 0
        AND cc.CUSTOMER_ID = :customer_id
        ORDER BY vlp.PLATE_1, vlp.PLATE_2, vlp.PROVINCE_TEXT
    """
    cursor.execute(query, {"customer_id": customer_id})
    rows = cursor.fetchall()
    columns = [col[0].lower() for col in cursor.description]
    return [dict(zip(columns, row)) for row in rows]

# ✅ ฟังก์ชันค้นหา SumTransection
def get_summary_by_customer_id_and_date(customer_id, start_date, end_date, date_type="EXIT"):
    # --- validation ---
    if not customer_id:
        raise ValueError("customer_id is required")

    if start_date > end_date:
        raise ValueError("Invalid date range")

    conn = get_connection()
    cursor = conn.cursor()

    # --- dynamic date condition ---
    if date_type == "PAYMENT":
        date_condition = """
        AND bi.PAYMENT_DATE >= TO_DATE(:start_date, 'YYYY-MM-DD')
        AND bi.PAYMENT_DATE < TO_DATE(:end_date, 'YYYY-MM-DD') +1
        """
    else:  # default = EXIT
        date_condition = """
        AND bo.EXIT_TXN_DATE >= TO_DATE(:start_date, 'YYYY-MM-DD')
        AND bo.EXIT_TXN_DATE < TO_DATE(:end_date, 'YYYY-MM-DD') +1
        """

    # --- main query ---
    query = f"""
        WITH sum_invoice AS (
            SELECT 
                bi.ORDER_NO "order_no",
                SUM(bi.TOLL_FARE) "bill_amount",
                MAX(bi.STATUS_PAYMENT) "status",
                MAX(bi.PAY_RECEIPT) "receipt_no",
                MAX(bi.FILE_RECEIPT_ID) "receipt_file_id"
            FROM BILLING_SERVICE.BILL_INVOICE bi 
            WHERE bi.DELETE_FLAG = 0 
              AND bi.TOLL_FARE > 0
            GROUP BY bi.ORDER_NO 
        )
        SELECT
            cb.BUSINESS_NAME "company_name",
            TO_CHAR(TRUNC(bo.EXIT_TXN_DATE),'DD/MM/YYYY') "tran_date",
            TO_CHAR(bo.EXIT_TXN_DATE, 'HH24:MI:SS') "tran_time",
            mpx.PLAZA_NAME "plaza",
            mlx.LANE_NAME "lane",
            bo.VEHICLE_PLATE1 "plate1",
            bo.VEHICLE_PLATE2 "plate2",
            mpv.PROVINCE_NAME_TH "province",
            CASE bi.INVOICE_TYPE 
                WHEN '1' THEN 'ค่าผ่านทาง' 
                WHEN '3' THEN 'ค่าปรับ' 
            END "type_inv",
            bi.TOLL_FARE "total_amount",
            s."bill_amount",
            bi.INVOICE_NO "invoice_no",
            CASE 
                WHEN bo.PAYMENT_CONDITION = 'BILL_CYCLE' THEN 'รายรอบบิล'
                WHEN bo.PAYMENT_CONDITION = 'BILL_TIME_AUTO' THEN 'รายครั้งชำระอัตโนมัติ'
                ELSE 'ชำระเองรายครั้ง'
            END "invoice_channel",
            s."status",
            CASE 
                WHEN bi.INVOICE_TYPE = 1 THEN TO_CHAR(bo.CREATE_DATE,'DD/MM/YYYY') 
            END "inv_date",
            CASE 
                WHEN bi.INVOICE_TYPE = 1 THEN TO_CHAR(bo.CREATE_DATE,'HH24:MI:SS') 
            END "inv_time",
            s."receipt_no",
            TO_CHAR(bi.PAYMENT_DATE,'DD/MM/YYYY') "payment_date",
            TO_CHAR(bi.PAYMENT_DATE,'HH24:MI:SS') "payment_time",
            s."receipt_file_id",
            cv.VEHICLE_ID "ref_group"
        FROM BILLING_SERVICE.BILL_ORDER bo 
        INNER JOIN BILLING_SERVICE.BILL_INVOICE bi 
            ON bo.ORDER_NO = bi.ORDER_NO AND bi.DELETE_FLAG = 0
        INNER JOIN sum_invoice s 
            ON bo.ORDER_NO = s."order_no"
        INNER JOIN CUSTOMER_SERVICE.CUST_CUSTOMER cc 
            ON bo.CUSTOMER_ID = cc.CUSTOMER_ID AND cc.DELETE_FLAG = 0
        LEFT JOIN CUSTOMER_SERVICE.CUST_VEHICLE cv 
            ON cv.CUSTOMER_ID = bo.CUSTOMER_ID 
           AND cv.ACCOUNT_ID = bo.TOLLING_ACCOUNT_ID
        INNER JOIN MASTER_SERVICE.MAS_HIGHWAY mhx 
            ON bo.EXIT_HIGHWAY_ID = mhx.HIGHWAY_ID AND mhx.DELETE_FLAG = 0
        INNER JOIN MASTER_SERVICE.MAS_PLAZA mpx 
            ON bo.EXIT_PLAZA_ID = mpx.PLAZA_ID AND mpx.DELETE_FLAG = 0
        INNER JOIN MASTER_SERVICE.MAS_LANE mlx 
            ON bo.EXIT_LANE_ID = mlx.LANE_ID AND mlx.DELETE_FLAG = 0
        LEFT JOIN MASTER_SERVICE.MAS_ADDR_PROVINCE mpv 
            ON bo.VEHICLE_PROVINCE_CODE = mpv.PROVINCE_CODE AND mpv.DELETE_FLAG = 0
        LEFT JOIN CUSTOMER_SERVICE.CUST_BUSINESS cb 
            ON cc.BUSINESS_ID = cb.BUSINESS_ID AND cb.DELETE_FLAG = 0
        WHERE bo.DELETE_FLAG = 0 
            --AND bi.PAY_REF_NO IN ('326060100000023415','326053000000012738')
          AND bo.CUSTOMER_ID = :customer_id
          {date_condition}
        ORDER BY cv.VEHICLE_ID, 3, 4
    """

    # --- execute ---
    cursor.execute(query, {
        "customer_id": customer_id,
        "start_date": start_date,
        "end_date": end_date
    })

    rows = cursor.fetchall()
    columns = [col[0].lower() for col in cursor.description]

    cursor.close()
    conn.close()

    return [dict(zip(columns, row)) for row in rows]

# ✅ ฟังก์ชันค้นหา Invoice Member
def search_member_invoices(plate1, plate2, province, invoice_no, customer_id, start_date, end_date):
    if not start_date or not end_date:
        raise ValueError("กรุณาระบุ start_date และ end_date")

    conn = get_connection()
    cursor = conn.cursor()

    query = """
        SELECT bo.CUSTOMER_ID ,bo.VEHICLE_PLATE1, bo.VEHICLE_PLATE2, map2.PROVINCE_NAME_TH ,bo.ENTRY_TXN_DATE, 
        mp.PLAZA_DESC ,bi. DUE_DATE, bi.TOLL_FARE ,bi.ORDER_NO, bi.INVOICE_NO 
        FROM BILLING_SERVICE.BILL_ORDER bo 
        JOIN BILLING_SERVICE.BILL_INVOICE bi ON bo.ORDER_NO = bi.ORDER_NO 
        JOIN MASTER_SERVICE.MAS_ADDR_PROVINCE map2 ON map2.PROVINCE_CODE = bo.VEHICLE_PROVINCE_CODE 
        JOIN MASTER_SERVICE.MAS_PLAZA mp ON mp.PLAZA_ID = bo.ENTRY_PLAZA_ID 
        WHERE bi.DELETE_FLAG = '0' AND TO_CHAR(bo.EXIT_TXN_DATE, 'YYYY-MM-DD') BETWEEN :start_date AND :end_date
    """
    params = {
        "start_date": start_date.strip(),
        "end_date": end_date.strip(),
    }

    if plate1:
        query += " bo.VEHICLE_PLATE1 = :plate1"
        params["plate1"] = plate1.strip()
    if plate2:
        query += " AND bo.VEHICLE_PLATE2 = :plate2"
        params["plate2"] = plate2.strip()
    if province:
        query += " bo.VEHICLE_PROVINCE_CODE = :province"
        params["province"] = province.strip()
    if invoice_no:
        query += " AND bi.INVOICE_NO = :invoice_no"
        params["invoice_no"] = invoice_no.strip()
    if customer_id:
        query += " AND bo.CUSTOMER_ID = :customer_id"
        params["customer_id"] = customer_id.strip()
    # if status:
    #     query += " AND a.STATUS = :status"
    #     params["status"] = status.strip()

    query += " ORDER BY b.TRANSACTION_DATE DESC"

    cursor.execute(query, params)
    rows = cursor.fetchall()
    columns = [col[0].lower() for col in cursor.description]
    return [dict(zip(columns, row)) for row in rows]

# ✅ ฟังก์ชันค้นหา Invoice NonMember
def search_nonmember_invoices(plate1, plate2, province, invoice_no, status, start_date, end_date):
    if not start_date or not end_date:
        raise ValueError("กรุณาระบุ start_date และ end_date")

    conn = get_connection()
    cursor = conn.cursor()

    query = """
		SELECT a.E_BILL_FILE_ID, b.TRANSACTION_DATE, a.INVOICE_NO, a.INVOICE_NO_REF,
               a.STATUS, a.INVOICE_TYPE, a.FEE_AMOUNT, a.FINE_AMOUNT, 
               a.PLATE1 || ' ' || a. PLATE2 AS LICENSE, PRV.DESCRIPTION AS PROVINCE,
               a.DISCOUNT, a.TOTAL_AMOUNT
        FROM INVOICE_SERVICE.MF_INVOICE_NONMEMBER a
        LEFT JOIN INVOICE_SERVICE.MF_INVOICE_DETAIL_NONMEMBER b ON a.INVOICE_NO = b.INVOICE_NO
        LEFT JOIN INVOICE_SERVICE.MF_INVOICE_MASTER_V_OFFICE PRV ON PRV.code = b.PROVINCE
        WHERE a.DELETE_FLAG = 0
          AND a.FEE_AMOUNT > 0
          AND a.INVOICE_TYPE != '3'
          AND TO_CHAR(b.TRANSACTION_DATE, 'YYYY-MM-DD') BETWEEN :start_date AND :end_date
    """

    params = {
        "start_date": start_date.strip(),
        "end_date": end_date.strip(),
    }

    if plate1:
        query += " AND a.PLATE1 = :plate1"
        params["plate1"] = plate1.strip()
    if plate2:
        query += " AND a.PLATE2 = :plate2"
        params["plate2"] = plate2.strip()
    if province:
        query += " AND a.PROVINCE = :province"
        params["province"] = province.strip()
    if invoice_no:
        query += " AND a.INVOICE_NO = :invoice_no"
        params["invoice_no"] = invoice_no.strip()
    if status:
        query += " AND a.STATUS = :status"
        params["status"] = status.strip()

    query += " ORDER BY b.TRANSACTION_DATE DESC"

    cursor.execute(query, params)
    rows = cursor.fetchall()
    columns = [col[0].lower() for col in cursor.description]
    return [dict(zip(columns, row)) for row in rows]

# ✅ ฟังก์ชันค้นหาใบเสร็จรับเงิน Member
def search_member_receipt(plate1, plate2, province, invoice_no, customer_id, start_date, end_date):
    conn = get_connection()
    cursor = conn.cursor()

    query = """
        SELECT a.RECEIPT_FILE_ID, b.TRANSACTION_DATE, a.INVOICE_NO, a.INVOICE_NO_REF,
               a.STATUS, a.INVOICE_TYPE, b.FEE_AMOUNT, a.COLLECTION_AMOUNT, 
               a.PLATE1 || ' ' || a. PLATE2 AS LICENSE, PRV.DESCRIPTION AS PROVINCE,
               a.DISCOUNT, a.TOTAL_AMOUNT, a.CUSTOMER_ID
        FROM INVOICE_SERVICE.MF_INVOICE a
        LEFT JOIN INVOICE_SERVICE.MF_INVOICE_DETAIL b ON a.INVOICE_NO = b.INVOICE_NO
        LEFT JOIN INVOICE_SERVICE.MF_INVOICE_MASTER_V_OFFICE PRV ON PRV.code = b.PROVINCE
        WHERE a.DELETE_FLAG = 0
            AND a.FEE_AMOUNT > 0
            AND a.INVOICE_TYPE != '3'
            AND a.STATUS = 'PAYMENT_SUCCESS'
    """
    params = {}

    if plate1:
        query += " AND a.PLATE1 = :plate1"
        params["plate1"] = plate1.strip()
    if plate2:
        query += " AND a.PLATE2 = :plate2"
        params["plate2"] = plate2.strip()
    if province:
        query += " AND a.PROVINCE = :province"
        params["province"] = province.strip()
    if start_date and end_date:
        query += " AND TO_CHAR(b.TRANSACTION_DATE, 'YYYY-MM-DD') BETWEEN :start_date AND :end_date"
        params["start_date"] = start_date.strip()
        params["end_date"] = end_date.strip()
    if invoice_no:
        query += " AND a.INVOICE_NO = :invoice_no"
        params["invoice_no"] = invoice_no.strip()
    if customer_id:
        query += " AND a.CUSTOMER_ID = :customer_id"
        params["customer_id"] = customer_id.strip()

    query += " ORDER BY b.TRANSACTION_DATE DESC"

    cursor.execute(query, params)
    rows = cursor.fetchall()
    columns = [col[0].lower() for col in cursor.description]
    return [dict(zip(columns, row)) for row in rows]

# ✅ ฟังก์ชันค้นหาใบเสร็จรับเงิน NonMember
def search_nonmember_receipt(plate1, plate2, province, invoice_no, start_date, end_date):
    conn = get_connection()
    cursor = conn.cursor()

    query = """
        SELECT a.RECEIPT_FILE_ID, b.TRANSACTION_DATE, a.INVOICE_NO, a.INVOICE_NO_REF,
               a.STATUS, a.INVOICE_TYPE, a.FEE_AMOUNT, a.FINE_AMOUNT, 
               a.PLATE1 || ' ' || a. PLATE2 AS LICENSE, PRV.DESCRIPTION AS PROVINCE,
               a.DISCOUNT, a.TOTAL_AMOUNT
        FROM INVOICE_SERVICE.MF_INVOICE_NONMEMBER a
        LEFT JOIN INVOICE_SERVICE.MF_INVOICE_DETAIL_NONMEMBER b ON a.INVOICE_NO = b.INVOICE_NO
        LEFT JOIN INVOICE_SERVICE.MF_INVOICE_MASTER_V_OFFICE PRV ON PRV.code = b.PROVINCE
        WHERE a.DELETE_FLAG = 0
            AND a.FEE_AMOUNT > 0
            AND a.INVOICE_TYPE != '3'
            AND a.STATUS = 'PAYMENT_SUCCESS'
    """
    params = {}

    if plate1:
        query += " AND a.PLATE1 = :plate1"
        params["plate1"] = plate1.strip()
    if plate2:
        query += " AND a.PLATE2 = :plate2"
        params["plate2"] = plate2.strip()
    if province:
        query += " AND a.PROVINCE = :province"
        params["province"] = province.strip()
    if start_date and end_date:
        query += " AND TO_CHAR(b.TRANSACTION_DATE, 'YYYY-MM-DD') BETWEEN :start_date AND :end_date"
        params["start_date"] = start_date.strip()
        params["end_date"] = end_date.strip()
    if invoice_no:
        query += " AND a.INVOICE_NO = :invoice_no"
        params["invoice_no"] = invoice_no.strip()

    query += " ORDER BY b.TRANSACTION_DATE DESC"

    cursor.execute(query, params)
    rows = cursor.fetchall()
    columns = [col[0].lower() for col in cursor.description]
    return [dict(zip(columns, row)) for row in rows]

# ✅ ฟังก์ชันค้นหาประวัติการผ่านทาง
def get_transection_search(start_date, end_date, plate1, plate2, province, status):
    if not start_date or not end_date:
        raise ValueError("กรุณาระบุ start_date และ end_date")
    
    conn = get_connection()
    cursor = conn.cursor()

    base_query = """
        SELECT 
            bo.TRANSACTION_ID,
            TO_CHAR(bo.EXIT_TXN_DATE,'DD-MM-YYYY') AS TRANS_DATE,
            TO_CHAR(bo.EXIT_TXN_DATE,'HH24:MI:SS') AS TRANS_TIME,
            bo.VEHICLE_PLATE1 || ' ' || bo.VEHICLE_PLATE2 AS LICESNE, map2.PROVINCE_NAME_TH AS PROVINCE,
            SUM(bi.TOLL_FARE) AS TOTAL_AMOUNT,
            mh.HQ_DESC AS HQ_NAME,
            mp.PLAZA_DESC AS PLAZA_NAME,
            MAX(bi.INVOICE_NO) AS INVOICE_NO,
            MAX(bi.STATUS_PAYMENT) AS STATUS_PAYMENT,
            MAX(ttd.EXIT_VEHICLE_BODY_PIC_DATA) AS BODY_PATH_PIC,
            MAX(ttd.EXIT_VEHICLE_PLATE_PIC_DATA) AS PLATE_PATH_PIC
        FROM BILLING_SERVICE.BILL_ORDER bo 
        JOIN BILLING_SERVICE.BILL_INVOICE bi 
            ON bo.ORDER_NO = bi.ORDER_NO 
        LEFT JOIN TXN_SERVICE.TXN_TRANSACTION_DETAIL ttd 
            ON bo.TRANSACTION_ID = ttd.TRANSACTION_ID
        JOIN MASTER_SERVICE.MAS_ADDR_PROVINCE map2 
            ON map2.PROVINCE_CODE = bo.VEHICLE_PROVINCE_CODE 
        JOIN MASTER_SERVICE.MAS_PLAZA mp 
            ON mp.PLAZA_ID = bo.ENTRY_PLAZA_ID 
        JOIN MASTER_SERVICE.MAS_HQ mh 
            ON mh.HQ_ID = bo.EXIT_HQ_ID 
        WHERE bo.VEHICLE_PLATE1 = :plate1 
          AND bo.VEHICLE_PLATE2 = :plate2 
          AND bo.VEHICLE_PROVINCE_CODE = :province
          AND bi.DELETE_FLAG = '0'
          AND TRUNC(bo.EXIT_TXN_DATE) BETWEEN TO_DATE(:start_date,'YYYY-MM-DD') 
                                          AND TO_DATE(:end_date,'YYYY-MM-DD')
    """

    params = {
        "plate1": plate1,
        "plate2": plate2,
        "province": province,
        "start_date": start_date,
        "end_date": end_date,
    }

    if status:
        base_query += " AND bi.STATUS_PAYMENT = :status"
        params["status"] = status

    base_query += """ 
        GROUP BY 
            bo.TRANSACTION_ID,
            bo.VEHICLE_PLATE1,
            bo.VEHICLE_PLATE2,
            map2.PROVINCE_NAME_TH,
            bo.EXIT_TXN_DATE,
            mh.HQ_DESC,
            mp.PLAZA_DESC,
            ttd.EXIT_VEHICLE_OVERALL_PIC_DATA,
            ttd.EXIT_VEHICLE_PLATE_PIC_DATA
        ORDER BY bo.EXIT_TXN_DATE DESC
    """

    cursor.execute(base_query, params)
    columns = [col[0].lower() for col in cursor.description]
    rows = cursor.fetchall()
    results = [dict(zip(columns, row)) for row in rows]

    cursor.close()
    conn.close()
    return results


# ✅ ฟังก์ชันตรวจสอบรายการผ่านทาง Member
def get_tran_member(start_date, end_date, plate1, plate2, province, status, plaza):
    if not start_date or not end_date:
        raise ValueError("กรุณาระบุ start_date และ end_date")
    
    conn = get_connection()
    cursor = conn.cursor()

    base_query = """
        SELECT TA.REF_TRANSACTION_ID, B.TRANSACTION_ID, 
            TO_CHAR(ADD_MONTHS(B.TRANSACTION_DATE, 543 * 12), 'DD/MM/YYYY') AS TranDate,
            TO_CHAR(B.TRANSACTION_DATE, 'HH24:MI:SS') AS TranTime,
            A.PLATE1 || ' ' || B.PLATE2 AS Licesne, 
            V.DESCRIPTION AS Province, W.DESCRIPTION AS WheelType,
            B.TOTAL_AMOUNT, H.NAME AS HQ, P.NAME AS Plaza, L.NAME AS Lane,
            A.STATUS, CA.BODY_PATH_PIC, CA.PLATE_PATH_PIC
        FROM INVOICE_SERVICE.MF_INVOICE A  
        INNER JOIN INVOICE_SERVICE.MF_INVOICE_DETAIL B ON A.INVOICE_NO = B.INVOICE_NO 
        LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_HQ H ON B.HQ_CODE = H.CODE  
        LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_PLAZA P ON B.PLAZA_CODE = P.CODE
        LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_LANE L ON B.LANE_CODE = L.CODE 
        LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_VEHICLE_OFFICE V ON A.PROVINCE = V.CODE 
        LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_FEE_WHEEL W ON B.VEHICLE_WHEEL = W.CODE
        LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MEMBER_TRANS_CAMERA CA ON B.TRANSACTION_ID = CA.TRANSACTION_ID
        LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MEMBER_TRANSACTION TA ON B.TRANSACTION_ID = TA.TRANSACTION_ID
        WHERE A.DELETE_FLAG = 0 
          AND A.INVOICE_TYPE != 3 
          AND A.TOTAL_AMOUNT != 0
          AND A.PLATE1 = :plate1 
          AND A.PLATE2 = :plate2 
          AND A.PROVINCE = :province 
          AND TO_CHAR(B.TRANSACTION_DATE, 'YYYY-MM-DD') BETWEEN :start_date AND :end_date
    """

    params = {
        "plate1": plate1,
        "plate2": plate2,
        "province": province,
        "start_date": start_date,
        "end_date": end_date,
    }

    if status:
        base_query += " AND A.STATUS = :status"
        params["status"] = status

    if plaza:
        base_query += " AND B.PLAZA_CODE = :plaza"
        params["plaza"] = plaza

    base_query += " ORDER BY B.TRANSACTION_DATE DESC"

    cursor.execute(base_query, params)
    columns = [col[0].lower() for col in cursor.description]
    rows = cursor.fetchall()
    results = [dict(zip(columns, row)) for row in rows]

    cursor.close()
    conn.close()
    return results

# ✅ ฟังก์ชันตรวจสอบรายการผ่านทาง Nonmember
def get_tran_nonmember(start_date, end_date, plate1, plate2, province, status, plaza):
    if not start_date or not end_date:
        raise ValueError("กรุณาระบุ start_date และ end_date")
    
    conn = get_connection()
    cursor = conn.cursor()

    base_query = """
        SELECT TA.REF_TRANSACTION_ID, B.TRANSACTION_ID, 
            TO_CHAR(ADD_MONTHS(B.TRANSACTION_DATE, 543 * 12), 'DD/MM/YYYY') AS TranDate,
            TO_CHAR(B.TRANSACTION_DATE, 'HH24:MI:SS') AS TranTime,
            A.PLATE1 || ' ' || B.PLATE2 AS Licesne, 
            V.DESCRIPTION AS Province, W.DESCRIPTION AS WheelType,
            B.TOTAL_AMOUNT, H.NAME AS HQ, P.NAME AS Plaza, L.NAME AS Lane,
            A.STATUS, CA.BODY_PATH_PIC, CA.PLATE_PATH_PIC
        FROM INVOICE_SERVICE.MF_INVOICE_NONMEMBER A  
        INNER JOIN INVOICE_SERVICE.MF_INVOICE_DETAIL_NONMEMBER B ON A.INVOICE_NO = B.INVOICE_NO 
        LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_HQ H ON B.HQ_CODE = H.CODE  
        LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_PLAZA P ON B.PLAZA_CODE = P.CODE
        LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_LANE L ON B.LANE_CODE = L.CODE 
        LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_VEHICLE_OFFICE V ON A.PROVINCE = V.CODE 
        LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_FEE_WHEEL W ON B.VEHICLE_WHEEL = W.CODE
        LEFT JOIN NONMEMBER_SERVICE.MF_NONM_TRANS_CAMERA CA ON B.TRANSACTION_ID = CA.TRANSACTION_ID
        LEFT JOIN NONMEMBER_SERVICE.MF_NONM_TRANSACTION TA ON B.TRANSACTION_ID = TA.TRANSACTION_ID
        WHERE A.DELETE_FLAG = 0 
          AND A.INVOICE_TYPE != 3 
          AND A.TOTAL_AMOUNT != 0
          AND A.PLATE1 = :plate1 
          AND A.PLATE2 = :plate2 
          AND A.PROVINCE = :province 
          AND TO_CHAR(B.TRANSACTION_DATE, 'YYYY-MM-DD') BETWEEN :start_date AND :end_date
    """

    params = {
        "plate1": plate1,
        "plate2": plate2,
        "province": province,
        "start_date": start_date,
        "end_date": end_date,
    }

    if status:
        base_query += " AND A.STATUS = :status"
        params["status"] = status

    if plaza:
        base_query += " AND B.PLAZA_CODE = :plaza"
        params["plaza"] = plaza

    base_query += " ORDER BY B.TRANSACTION_DATE DESC"

    cursor.execute(base_query, params)
    columns = [col[0].lower() for col in cursor.description]
    rows = cursor.fetchall()
    results = [dict(zip(columns, row)) for row in rows]

    cursor.close()
    conn.close()
    return results

# ✅ ฟังก์ชันตรวจสอบรายการผ่านทาง illegal
def get_tran_illegal(start_date, end_date, plate1, plate2, province, plaza):
    conn = get_connection()
    cursor = conn.cursor()

    base_query = """
        SELECT A.TRANSACTION_ID, TO_CHAR(ADD_MONTHS(A.TRANSACTION_DATE, 543 * 12), 'DD/MM/YYYY') AS TranDate,
            TO_CHAR(A.TRANSACTION_DATE, 'HH24:MI:SS') AS TranTime,
            A.VEHICLE_LICENSE_1 || ' ' || A.VEHICLE_LICENSE_2 AS Licesne, B.DESCRIPTION AS Province, C.DESCRIPTION AS WheelType,
            H.NAME AS HQ, P.NAME AS Plaza, L.NAME AS Lane, CA.BODY_PATH_PIC, CA.PLATE_PATH_PIC
        FROM VERIFY_ILLEGAL_SERVICE.MF_VEILL_ILLEGAL_TRANSACTION A
        LEFT JOIN VERIFY_ILLEGAL_SERVICE.MF_VEILL_MASTER_VHC_OFFICE B ON B.CODE = A.VEHICLE_PROVINCE
        LEFT JOIN VERIFY_ILLEGAL_SERVICE.MF_VEILL_MAS_FEE_WHEEL C ON C.CODE = A.VEHICLE_WHEEL_CODE
        LEFT JOIN VERIFY_ILLEGAL_SERVICE.MF_VEILL_MASTER_HQ H ON H.CODE = A.HQ_CODE
        LEFT JOIN VERIFY_ILLEGAL_SERVICE.MF_VEILL_MASTER_PLAZA P ON P.CODE = A.PLAZA_CODE
        LEFT JOIN VERIFY_ILLEGAL_SERVICE.MF_VEILL_MASTER_LANE L ON L.CODE = A.LANE_CODE
        LEFT JOIN VERIFY_ILLEGAL_SERVICE.MF_VEILL_ILLEGAL_TRANS_CAMERA CA ON A.TRANSACTION_ID = CA.TRANSACTION_ID
        WHERE A.DELETE_FLAG = 0 
          AND A.VEHICLE_LICENSE_1 = :plate1 
          AND A.VEHICLE_LICENSE_2 = :plate2 
          AND A.VEHICLE_PROVINCE = :province 
          AND TO_CHAR(A.TRANSACTION_DATE, 'YYYY-MM-DD') BETWEEN :start_date AND :end_date
    """

    params = {
        "plate1": plate1,
        "plate2": plate2,
        "province": province,
        "start_date": start_date,
        "end_date": end_date,
    }

    if plaza:
        base_query += " AND A.PLAZA_CODE = :plaza"
        params["plaza"] = plaza

    base_query += " ORDER BY A.TRANSACTION_DATE DESC"

    cursor.execute(base_query, params)
    columns = [col[0].lower() for col in cursor.description]
    rows = cursor.fetchall()
    results = [dict(zip(columns, row)) for row in rows]

    cursor.close()
    conn.close()
    return results

# ✅ ฟังก์ชัน Transection Detail
def fetch_tran_details(ids: List[str], id_type: str):
    conn = get_connection()
    cursor = conn.cursor()

    results = []
    batch_size = 1000
    for i in range(0, len(ids), batch_size):
        batch_ids = ids[i:i+batch_size]
        placeholders = ','.join([f':{j+1}' for j in range(len(batch_ids))])
        
        sql = f"""
        WITH combined_invoices AS (
            SELECT 
                mi2.REF_TRANSACTION_ID,
                mi1.TRANSACTION_ID,
                mi.INVOICE_NO,
                mi.INVOICE_NO_REF,
                mi.REF_GROUP_INVOICE,
                TO_CHAR(ADD_MONTHS(mi.PAYMENT_DATE, 543 * 12), 'MM/YYYY') AS "วันที่รับชำระเงิน",
                TO_CHAR(ADD_MONTHS(mi.PAYMENT_DATE, 543 * 12), 'DD/MM/YYYY') AS "วันที่รับชำระเงิน1",
                TO_CHAR(mi.PAYMENT_DATE, 'HH24:MI:SS') AS "เวลาที่ชำระ",
                mi.PLATE1 || ' ' || mi.PLATE2 AS "ป้ายทะเบียน",
                V.DESCRIPTION AS "จังหวัด",  
                TO_CHAR(ADD_MONTHS(mi1.TRANSACTION_DATE, 543 * 12), 'DD/MM/YYYY') AS "วันเวลาผ่านทาง",   
                TO_CHAR(mi1.TRANSACTION_DATE, 'HH24:MI:SS') AS "เวลาผ่านทาง",       
                mi1.FEE_AMOUNT,   
                0 AS "รายการค่าปรับ x2",
                CASE 
                    WHEN mi.INVOICE_NO_REF IS NOT NULL THEN mi.FEE_AMOUNT * 10
                    ELSE 0
                END AS "รายการค่าปรับ x10",
                mi.TOTAL_AMOUNT, 
                mi.STATUS,  
                'NONMEMBER' AS "สถานะสมาชิก",     
                CASE 
                    WHEN mi2.VEHICLE_WHEEL_CODE = 'VWHEL0001' THEN 'C1'
                    WHEN mi2.VEHICLE_WHEEL_CODE = 'VWHEL0002' THEN 'C2'
                    WHEN mi2.VEHICLE_WHEEL_CODE = 'VWHEL0003' THEN 'C3'
                    ELSE mi2.VEHICLE_WHEEL_CODE
                END AS "ประเภทรถ",   
                P.NAME AS "ด่าน",     
                mi.DISCOUNT, 
                mi.PAYMENT_CHANNEL AS "ช่องทางชำระ",
                'NONMEMBERBILLTIME' AS "รูปแบบการชำระ" 
            FROM INVOICE_SERVICE.MF_INVOICE_NONMEMBER mi
            LEFT JOIN INVOICE_SERVICE.MF_INVOICE_DETAIL_NONMEMBER mi1 ON mi.INVOICE_NO = mi1.INVOICE_NO
            LEFT JOIN NONMEMBER_SERVICE.MF_NONM_TRANSACTION mi2 ON mi1.TRANSACTION_ID = mi2.TRANSACTION_ID
            LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_VEHICLE_OFFICE V ON mi.PROVINCE = V.CODE
            LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_PLAZA P ON mi1.PLAZA_CODE = P.CODE 
            WHERE mi.INVOICE_TYPE IN (0,1,2) AND mi.CREATE_CHANNEL != 'Dispute Service'
            UNION ALL
            SELECT 
                mi2.REF_TRANSACTION_ID,
                mi1.TRANSACTION_ID,
                mi.INVOICE_NO,
                mi.INVOICE_NO_REF,
                mi.REF_GROUP_INVOICE,
                TO_CHAR(ADD_MONTHS(mi.PAYMENT_DATE, 543 * 12), 'MM/YYYY') AS "วันที่รับชำระเงิน",
                TO_CHAR(ADD_MONTHS(mi.PAYMENT_DATE, 543 * 12), 'DD/MM/YYYY') AS "วันที่รับชำระเงิน1",
                TO_CHAR(mi.PAYMENT_DATE, 'HH24:MI:SS') AS "เวลาที่ชำระ",
                mi.PLATE1 || ' ' || mi.PLATE2 AS "ป้ายทะเบียน",
                V.DESCRIPTION AS "จังหวัด",  
                TO_CHAR(ADD_MONTHS(mi1.TRANSACTION_DATE, 543 * 12), 'DD/MM/YYYY') AS "วันเวลาผ่านทาง",   
                TO_CHAR(mi1.TRANSACTION_DATE, 'HH24:MI:SS') AS "เวลาผ่านทาง",       
                mi1.FEE_AMOUNT,   
                mi1.COLLECTION_AMOUNT AS "รายการค่าปรับ x2",   -- ✅ Member ใช้ COLLECTION_AMOUNT
                0 AS "รายการค่าปรับ x10",
                mi.TOTAL_AMOUNT,
                mi.STATUS,
                'MEMBER' AS "สถานะสมาชิก",    
                CASE 
                    WHEN mi2.VEHICLE_WHEEL_CODE = 'VWHEL0001' THEN 'C1'
                    WHEN mi2.VEHICLE_WHEEL_CODE = 'VWHEL0002' THEN 'C2'
                    WHEN mi2.VEHICLE_WHEEL_CODE = 'VWHEL0003' THEN 'C3'
                    ELSE mi2.VEHICLE_WHEEL_CODE
                END AS "ประเภทรถ",   
                P.NAME AS "ด่าน",     
                mi.DISCOUNT, 
                mi.PAYMENT_CHANNEL AS "ช่องทางชำระ",
                mi.INVOICE_CHANNEL  AS "รูปแบบการชำระ" 
            FROM INVOICE_SERVICE.MF_INVOICE mi
            LEFT JOIN INVOICE_SERVICE.MF_INVOICE_DETAIL mi1 ON mi.INVOICE_NO = mi1.INVOICE_NO
            LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MEMBER_TRANSACTION mi2 ON mi1.TRANSACTION_ID = mi2.TRANSACTION_ID
            LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_VEHICLE_OFFICE V ON mi.PROVINCE = V.CODE
            LEFT JOIN CUSTOMER_SERVICE.MF_CUST_MASTER_PLAZA P ON mi1.PLAZA_CODE = P.CODE
            WHERE mi.INVOICE_TYPE IN (0,1,2) AND mi.CREATE_CHANNEL != 'Dispute Service'
        )
        SELECT DISTINCT * FROM combined_invoices
        WHERE {id_type} IN ({placeholders})
        """
        try:
            cursor.execute(sql, batch_ids)
            rows = cursor.fetchall()
            cols = [desc[0] for desc in cursor.description]
            batch_result = [dict(zip(cols, row)) for row in rows]
            results.extend(batch_result)
        except Exception as e:
            print(f"❌ Batch failed at index {i}: {e}")

    return results

# ✅ ฟังก์ชัน ตรวจสอบประวัติการชำระเงิน
def get_reconcile(channel: str, ids: list[str]):
    sql_template = CHANNEL_SQL_MAP.get(channel)
    if sql_template is None:
        raise ValueError(f"ไม่รองรับ channel: {channel}")

    if not ids:
        return []
    if len(ids) > 1000:        # Oracle limit
        raise ValueError("รองรับสูงสุด 1000 ID")

    # ---------- สร้าง placeholders :1, :2, ... ----------
    placeholders = ", ".join(f":{i+1}" for i in range(len(ids)))
    sql = sql_template.format(placeholders=placeholders)

    with get_connection() as conn, conn.cursor() as cur:
        # ส่ง list/tuple ตรง ๆ  -> ใช้ positional bind
        cur.execute(sql, ids)     # <-- สำคัญ: ไม่ต้อง dict
        cols = [c[0].lower() for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    
# ✅ ฟังก์ชันตรวจสอบข้อมูลรถ
def search_car(plate1, plate2, province):
    conn = get_connection()
    cursor = conn.cursor()

    query = """
        SELECT * 
        FROM CUSTOMER_SERVICE.MF_CUST_VEHICLE_INFO a 
        WHERE
    """
    params = {}
    if plate1:
        query += " a.PLATE1 = :plate1"
        params["plate1"] = plate1.strip()
    if plate2:
        query += " AND a.PLATE2 = :plate2"
        params["plate2"] = plate2.strip()
    if province:
        query += " AND a.PROVINCE = :province"
        params["province"] = province.strip()

    query += " ORDER BY a.CREATE_DATE DESC"

    cursor.execute(query, params)
    rows = cursor.fetchall()
    columns = [col[0].lower() for col in cursor.description]

    return [dict(zip(columns, row)) for row in rows]
    
# ✅ ฟังก์ชันตรวจสอบข้อมูลรูปภาพลงทะเบียนสมาชิก
def search_images_register(car_id, customer_id):
    conn = get_connection()
    cursor = conn.cursor()

    # รูปภาพรถ
    query_img_car = """
        SELECT FILE_ID, TYPE, FILE_TYPE
        FROM CUSTOMER_SERVICE.MF_CUST_VEHICLE_INFO_FILE
        WHERE DELETE_FLAG ='0' 
    """
    params_img_car = {}
    if car_id:
        query_img_car += " AND VEHICLE_INFO_ID = :car_id"
        params_img_car["car_id"] = str(car_id).strip()
    cursor.execute(query_img_car, params_img_car) 
    rows_img_car = cursor.fetchall()
    columns_img_car = [col[0].lower() for col in cursor.description]


    # ข้อมูล ผชท
    query_customer = """
        SELECT * FROM CUSTOMER_SERVICE.MF_CUST_INFO mci WHERE CUSTOMER_ID = :customer_id
    """
    params_customer = {}
    if customer_id:
        params_customer["customer_id"] = customer_id.strip()
    query_customer += " ORDER BY CREATE_DATE DESC"    
    cursor.execute(query_customer, params_customer)  
    rows_customer = cursor.fetchone()
    id_customer = rows_customer[0]
    
    # รูปภาพ ผชท 
    query_img_customer = """
        SELECT FILE_ID, TYPE, NVL(FILE_TYPE, 'jpg') AS FILE_TYPE 
        FROM CUSTOMER_SERVICE.MF_CUST_INFO_IMAGES 
        WHERE DELETE_FLAG = 0 
    """
    params_img_customer = {}
    if id_customer:
        query_img_customer += " AND CUSTOMER_INFO_ID = :id_customer"
        params_img_customer["id_customer"] = str(id_customer).strip()

    cursor.execute(query_img_customer, params_img_customer) 
    rows_img_customer = cursor.fetchall()
    columns_img_customer = [col[0].lower() for col in cursor.description]

    result_img_customer = [dict(zip(columns_img_customer, row)) for row in rows_img_customer]
    result_img_car = [dict(zip(columns_img_car, row)) for row in rows_img_car]

    return result_img_customer + result_img_car

