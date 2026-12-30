/* packgo_guard.c - q3vm protected code bundle key derivation and decryption. */

int pg_raw_size(void);
int pg_raw_read(int offset, unsigned char *dst, int len);
int pg_notice_read(unsigned char *dst, int maxlen);
int pg_sha256(const unsigned char *data, int len, unsigned char *out);
int pg_aes_gcm_decrypt(const unsigned char *key, unsigned int compressed_size);
int pg_plain_size(void);
int pg_decompress(int algorithm, unsigned int expected_size);
int pg_inner_size(void);
int pg_store_raw_inner(void);

#define PG_QVM_OK 0
#define PG_QVM_ERR_TRUNCATED 1
#define PG_QVM_ERR_HEADER 2
#define PG_QVM_ERR_SIZE 3
#define PG_QVM_ERR_ALGORITHM 4
#define PG_QVM_ERR_TOO_LARGE 5
#define PG_QVM_ERR_KEY 6
#define PG_QVM_ERR_PAYLOAD_SIZE 7
#define PG_QVM_ERR_CRYPTO 8
#define PG_QVM_ERR_DECOMPRESS 9
#define PG_QVM_ERR_DECOMPRESS_SIZE 10
#define PG_QVM_ERR_RAW_COPY 11

static int decrypt_code_bundle_payload(void);

int vmMain(int command, int arg0, int arg1, int arg2, int arg3, int arg4,
           int arg5, int arg6, int arg7, int arg8, int arg9, int arg10,
           int arg11)
{
    if (command == 1)
    {
        return decrypt_code_bundle_payload();
    }
    return -1;
}

static void wipe_bytes(unsigned char *data, int length)
{
    volatile unsigned char *cursor = data;
    while (length > 0)
    {
        *cursor = 0;
        ++cursor;
        --length;
    }
}

static unsigned int read_le32(const unsigned char *data)
{
    return ((unsigned int)data[0]) |
           (((unsigned int)data[1]) << 8) |
           (((unsigned int)data[2]) << 16) |
           (((unsigned int)data[3]) << 24);
}

static int derive_code_key(unsigned char *key)
{
    unsigned char notice[768];
    int length;
    int ok;
    length = pg_notice_read(notice, 768);
    if (length <= 0 || length > 768)
    {
        wipe_bytes(notice, 768);
        return 0;
    }
    ok = pg_sha256(notice, length, key);
    wipe_bytes(notice, 768);
    if (!ok)
    {
        wipe_bytes(key, 32);
        return 0;
    }
    return 1;
}

static int decrypt_code_bundle_payload(void)
{
    static const unsigned char magic[8] = {
        80, 71, 67, 79, 68, 69, 48, 49
    };
    unsigned char header[44];
    unsigned char key[32];
    unsigned int raw_size;
    unsigned int version;
    unsigned int algorithm;
    unsigned int compressed_lo;
    unsigned int compressed_hi;
    unsigned int plain_lo;
    unsigned int plain_hi;
    int index;

    raw_size = (unsigned int)pg_raw_size();
    if (raw_size < 60U)
    {
        return PG_QVM_ERR_TRUNCATED;
    }
    if (!pg_raw_read(0, header, 44))
    {
        return PG_QVM_ERR_HEADER;
    }
    for (index = 0; index < 8; ++index)
    {
        if (header[index] != magic[index])
        {
            return PG_QVM_ERR_HEADER;
        }
    }
    version = read_le32(header + 8);
    algorithm = read_le32(header + 12);
    compressed_lo = read_le32(header + 28);
    compressed_hi = read_le32(header + 32);
    plain_lo = read_le32(header + 36);
    plain_hi = read_le32(header + 40);
    if (version != 1U)
    {
        return PG_QVM_ERR_HEADER;
    }
    if (compressed_hi != 0U || compressed_lo != raw_size - 60U)
    {
        return PG_QVM_ERR_SIZE;
    }
    if (algorithm != 0U && algorithm != 4U)
    {
        return PG_QVM_ERR_ALGORITHM;
    }
    if (plain_hi != 0U || plain_lo > 0x80000000U)
    {
        return PG_QVM_ERR_TOO_LARGE;
    }
    if (!derive_code_key(key))
    {
        return PG_QVM_ERR_KEY;
    }
    if (!pg_aes_gcm_decrypt(key, compressed_lo))
    {
        wipe_bytes(key, 32);
        return PG_QVM_ERR_CRYPTO;
    }
    wipe_bytes(key, 32);
    if (algorithm == 4U)
    {
        if (!pg_decompress(4, plain_lo))
        {
            return PG_QVM_ERR_DECOMPRESS;
        }
        if ((unsigned int)pg_inner_size() != plain_lo)
        {
            return PG_QVM_ERR_DECOMPRESS_SIZE;
        }
    }
    else
    {
        if ((unsigned int)pg_plain_size() != plain_lo)
        {
            return PG_QVM_ERR_PAYLOAD_SIZE;
        }
        if (!pg_store_raw_inner())
        {
            return PG_QVM_ERR_RAW_COPY;
        }
    }
    return PG_QVM_OK;
}