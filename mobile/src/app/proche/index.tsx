// Page provisoire posée par D (D-01) pour que la navigation fonctionne : à remplacer par E.
import { StyleSheet, Text, View } from 'react-native';

export default function TrustedContactScreen() {
  return (
    <View style={styles.screen}>
      <Text style={styles.text}>Espace du proche en construction.</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: 20, backgroundColor: '#FFFFFF' },
  text: { fontSize: 24, textAlign: 'center', color: '#111111' },
});
