<%@ page contentType="text/html; charset=UTF-8" pageEncoding="UTF-8" import="java.sql.*, java.nio.file.*, java.util.*" %><%!
  // 예제 방명록: 웹 서버 → 이 앱(Tomcat) → MySQL
  static Connection open() throws Exception {
    Class.forName("com.mysql.cj.jdbc.Driver");
    String pw = Files.readString(Path.of(System.getenv("DB_PASSWORD_FILE"))).trim();
    return DriverManager.getConnection("jdbc:mysql://" + System.getenv("DB_HOST") + "/" + System.getenv("DB_NAME") + "?sslMode=REQUIRED&connectTimeout=3000",
        System.getenv("DB_USER"), pw);
  }
  static String safe(String s) {
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\"", "&quot;");
  }
%><%
  request.setCharacterEncoding("UTF-8");
  List<String> rows = new ArrayList<>();
  try (Connection db = open(); Statement st = db.createStatement()) {
    st.execute("CREATE TABLE IF NOT EXISTS notes (id INT AUTO_INCREMENT PRIMARY KEY, text VARCHAR(200) NOT NULL) CHARACTER SET utf8mb4");
    String text = request.getMethod().equals("POST") ? request.getParameter("text") : null;
    if (text != null && !text.isBlank()) {
      try (PreparedStatement p = db.prepareStatement("INSERT INTO notes (text) VALUES (?)")) {
        p.setString(1, text.strip().substring(0, Math.min(200, text.strip().length())));
        p.executeUpdate();
      }
      response.sendRedirect("/");
      return;
    }
    try (ResultSet r = st.executeQuery("SELECT text FROM notes ORDER BY id DESC LIMIT 50")) {
      while (r.next()) rows.add(r.getString(1));
    }
  }
%><!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>방명록</title>
<style>body{font:18px/1.7 system-ui,sans-serif;max-width:40rem;margin:8vh auto;padding:0 1rem}input,button{font:inherit;padding:.3rem .6rem}</style></head>
<body><h1>방명록</h1><p>DAC로 만든 Java 예제 앱입니다. 적은 글은 데이터베이스에 저장됩니다.</p>
<form method="post" action="/"><input name="text" maxlength="200" required aria-label="글"> <button>남기기</button></form>
<ul><% for (String s : rows) { %><li><%= safe(s) %></li><% } %></ul></body></html>
