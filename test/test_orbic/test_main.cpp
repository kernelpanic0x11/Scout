#include <unity.h>
#include <OrbicReport.h>
orbic::Report read(const char* text) {
    orbic::Report r;
    while (*text) r.put(*text++);
    r.finish(); return r;
}
void metadata_and_warnings() {
    auto r = read("{\"analyzers\":[],\"rayhunter\":{},\"report_version\":2}\n"
                  "{\"events\":[null,{\"event_type\":\"Informational\"},{\"event_type\":\"High\"}]}\n"
                  "{\"events\":[{\"event_type\":\"Low\"},{\"event_type\":\"Medium\"}]}\n");
    TEST_ASSERT_TRUE(r.complete()); TEST_ASSERT_EQUAL_UINT32(3, r.count());
}
void known_zero_vs_unknown() {
    TEST_ASSERT_TRUE(read("{\"report_version\":2}\n").complete());
    TEST_ASSERT_EQUAL_UINT32(0, read("{\"report_version\":2}\n{\"events\":[null]}\n").count());
    TEST_ASSERT_FALSE(read("").complete());
    TEST_ASSERT_FALSE(read("{}").complete());
    TEST_ASSERT_FALSE(read("{\"report_version\":99}").complete());
    TEST_ASSERT_FALSE(read("{\"events\":\"bad\"}").complete());
    TEST_ASSERT_FALSE(read("{\"events\":").complete());
}
void line_limit_is_not_zero() {
    orbic::Report r;
    for (unsigned i = 0; i < 5000; ++i) r.put('x');
    r.finish(); TEST_ASSERT_FALSE(r.complete());
}
int main() { UNITY_BEGIN(); RUN_TEST(metadata_and_warnings); RUN_TEST(known_zero_vs_unknown); RUN_TEST(line_limit_is_not_zero); return UNITY_END(); }
