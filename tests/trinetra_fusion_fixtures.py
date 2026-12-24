"""Synthetic multi-domain fusion scenario (fabricated identifiers only)."""

CDR = (b"call_id,timestamp,caller_num,receiver_num,duration_sec,caller_name,imei\n"
       b"C1,2026-03-01T10:00:00Z,+15550101,+15550199,120,Asha Rao,490154203237518\n"
       b"C2,2026-03-01T10:30:00Z,+15550102,+15550199,60,Asha R,490154203237518\n"
       b"C3,2026-03-01T11:00:00Z,+15550150,+15550101,30,Vikram Iyer,356938035643809\n"
       b"C4,2026-03-02T09:00:00Z,+919876543210,+15550199,20,Asha Rao,490154203237518\n"
       b"C5,2026-03-02T09:30:00Z,+449876543210,+15550177,25,Tom Hale,353918050000002\n")

BANK = (b"txn_id,timestamp,sender_acc,beneficiary_acc,amount,currency,sender_name,ip\n"
        b"T1,2026-03-01T10:05:00Z,ACC778801,ACC990011,2500,INR,Asha Rao,198.51.100.7\n"
        b"T2,2026-03-01T15:00:00Z,ACC990011,ACC555000,900,INR,Ravi Menon,10.0.0.5\n")

SOCIAL = (b"post_id,timestamp,user_handle,target_handle,platform,display_name,phone,ip\n"
          b"S1,2026-03-01T10:09:00Z,@asha_r,@news_desk,X,Asha Rao,+15550101,198.51.100.7\n"
          b"S2,2026-03-01T12:00:00Z,@meera_s,@news_desk,X,Meera Shah,+15550150,203.0.113.50\n"
          b"S3,2026-03-01T15:05:00Z,@unrelated,@news_desk,X,Kiran Das,,10.0.0.5\n")

EXHIBITS = (b"item_id,description,collected_by,phone,person_name,collected_at\n"
            b"EX-1,Handset seized,officer-7,9876543210,Asha Rao,2026-03-03T09:00:00Z\n")
