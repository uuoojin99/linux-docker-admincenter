FROM tomcat:11.0-jre21-temurin@sha256:44967b235bf700293c841b545189e639fef088fcef399ffbf6d6c9d4c591932d
ADD --checksum=sha256:cef70caf532833c9ab8f41f74773ce22c08bf503fad215c9c2ee1e9db87e759e https://repo1.maven.org/maven2/com/mysql/mysql-connector-j/26.10.0/mysql-connector-j-26.10.0.jar /usr/local/tomcat/lib/mysql-connector-j.jar
COPY src/ /usr/local/tomcat/webapps/ROOT/
RUN chmod 0644 /usr/local/tomcat/lib/mysql-connector-j.jar && cd /usr/local/tomcat && mkdir -p conf/Catalina logs temp work && chown -R 10001:10001 conf logs temp work webapps
USER 10001:10001
